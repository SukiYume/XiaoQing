"""QingPet 的 SQLite 表、索引与约束。"""

import sqlite3

CURRENT_SCHEMA_VERSION = 9


def _create_identity_schema(cursor: sqlite3.Cursor) -> None:
    """创建用户、宠物、背包和群配置等权威数据表。"""

    cursor.execute(
        "CREATE TABLE IF NOT EXISTS channel_groups (id INTEGER PRIMARY KEY, scope TEXT NOT NULL UNIQUE)"
    )
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
            coins INTEGER DEFAULT 100, friendship_points INTEGER DEFAULT 0,
            today_coins_earned INTEGER DEFAULT 0,
            today_feed_count INTEGER DEFAULT 0, today_clean_count INTEGER DEFAULT 0,
            today_play_count INTEGER DEFAULT 0, today_train_count INTEGER DEFAULT 0,
            today_explore_count INTEGER DEFAULT 0,
            today_visit_count INTEGER DEFAULT 0, today_gift_count INTEGER DEFAULT 0,
            total_feed_count INTEGER DEFAULT 0, total_clean_count INTEGER DEFAULT 0,
            total_play_count INTEGER DEFAULT 0, total_train_count INTEGER DEFAULT 0,
            total_explore_count INTEGER DEFAULT 0,
            total_visit_count INTEGER DEFAULT 0, total_gift_count INTEGER DEFAULT 0,
            last_visit_time TEXT, last_gift_time TEXT,
            trustee_until TEXT, is_banned BOOLEAN DEFAULT 0, ban_until TEXT,
            today_free_feed_count INTEGER DEFAULT 0, today_message_count INTEGER DEFAULT 0,
            total_free_feed_count INTEGER DEFAULT 0, total_message_count INTEGER DEFAULT 0,
            titles TEXT DEFAULT '[]', created_at TEXT, last_active TEXT,
            version INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, group_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS pets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
            name TEXT NOT NULL, stage TEXT NOT NULL, form TEXT DEFAULT '普通',
            hunger INTEGER DEFAULT 100, mood INTEGER DEFAULT 100,
            clean INTEGER DEFAULT 100, energy INTEGER DEFAULT 100,
            health INTEGER DEFAULT 100, age INTEGER DEFAULT 0,
            experience INTEGER DEFAULT 0, intimacy INTEGER DEFAULT 0,
            personality TEXT DEFAULT '活泼', favorite_food TEXT,
            status TEXT DEFAULT '正常', status_expire_time TEXT,
            dress_hat TEXT, dress_clothes TEXT, dress_accessory TEXT,
            dress_background TEXT,
            last_update TEXT, last_feed TEXT, last_clean TEXT,
            last_play TEXT, last_train TEXT, last_explore TEXT,
            likes INTEGER DEFAULT 0, created_at TEXT, decay_remainders TEXT NOT NULL DEFAULT '{}',
            version INTEGER NOT NULL DEFAULT 0,
            UNIQUE (user_id, group_id)
        )
    """)
    cursor.execute("""CREATE TABLE IF NOT EXISTS inventories (
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        items TEXT, version INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, group_id))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS group_configs (
        group_id INTEGER PRIMARY KEY, enabled BOOLEAN DEFAULT 1,
        economy_multiplier REAL DEFAULT 1.0, decay_multiplier REAL DEFAULT 1.0,
        trade_enabled BOOLEAN DEFAULT 0, activity_enabled BOOLEAN DEFAULT 1,
        sensitive_words TEXT DEFAULT '[]')""")


def _create_interaction_schema(cursor: sqlite3.Cursor) -> None:
    """创建活动、任务、留言、展示会、配额和调度状态表。"""

    cursor.execute("""CREATE TABLE IF NOT EXISTS operation_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL,
        user_id TEXT NOT NULL, target_user_id TEXT,
        operation_type TEXT NOT NULL, params TEXT,
        result TEXT DEFAULT 'success', created_at TEXT)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS activities (
        id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL,
        activity_type TEXT NOT NULL, title TEXT DEFAULT '',
        description TEXT DEFAULT '', target_value INTEGER NOT NULL,
        current_value INTEGER DEFAULT 0, reward_coins INTEGER DEFAULT 0,
        reward_items TEXT DEFAULT '{}', start_time TEXT, end_time TEXT,
        is_active BOOLEAN DEFAULT 0)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS tasks (
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        task_type TEXT NOT NULL, target_value INTEGER NOT NULL,
        current_value INTEGER DEFAULT 0, reward_coins INTEGER DEFAULT 0,
        claimed BOOLEAN DEFAULT 0, created_date TEXT,
        created_at TEXT, PRIMARY KEY (user_id, group_id, task_type, created_date))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS message_board (
        id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL,
        from_user_id TEXT NOT NULL, to_user_id TEXT NOT NULL,
        message TEXT NOT NULL, created_at TEXT)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS pet_shows (
        id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL,
        title TEXT DEFAULT '宠物展示会', status TEXT DEFAULT 'active', settled_at TEXT,
        start_time TEXT, end_time TEXT, is_active BOOLEAN DEFAULT 0)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS pet_show_votes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        show_id INTEGER NOT NULL, voter_user_id TEXT NOT NULL,
        pet_user_id TEXT NOT NULL, created_at TEXT)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS command_timestamps (
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL, timestamp REAL NOT NULL)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS action_quotas (
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL, action TEXT NOT NULL,
        period_date TEXT NOT NULL, action_count INTEGER NOT NULL DEFAULT 0,
        available_at REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, group_id, action, period_date)
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS scheduler_runs (
        job_name TEXT NOT NULL, period_key TEXT NOT NULL,
        claimed_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'running', lease_until TEXT,
        attempt_count INTEGER NOT NULL DEFAULT 1, completed_at TEXT,
        PRIMARY KEY (job_name, period_key)
    )""")


def _sync_daily_coin_cap_trigger(cursor: sqlite3.Cursor, daily_coin_limit: int) -> None:
    """重建每日金币触发器，使部署后的上限配置立即成为数据库约束。"""

    cursor.execute("DROP TRIGGER IF EXISTS trg_users_daily_coin_cap")
    cursor.execute(f"""CREATE TRIGGER IF NOT EXISTS trg_users_daily_coin_cap
        AFTER UPDATE OF today_coins_earned ON users
        WHEN NEW.today_coins_earned > {daily_coin_limit}
        BEGIN
            UPDATE users SET
                coins = MAX(0, NEW.coins - (NEW.today_coins_earned - {daily_coin_limit})),
                today_coins_earned = {daily_coin_limit}
            WHERE user_id = NEW.user_id AND group_id = NEW.group_id;
        END""")


def _create_settlement_schema(cursor: sqlite3.Cursor, daily_coin_limit: int) -> None:
    """创建幂等结算、资产账本、奖励领取及余额约束结构。"""

    cursor.execute("""CREATE TABLE IF NOT EXISTS asset_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        asset_type TEXT NOT NULL, delta INTEGER NOT NULL,
        reason TEXT NOT NULL, reference_id TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (asset_type, reference_id)
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS asset_reconciliation_checkpoints (
        group_id INTEGER NOT NULL, asset_type TEXT NOT NULL,
        balance INTEGER NOT NULL, ledger_total INTEGER NOT NULL,
        checked_at TEXT NOT NULL,
        PRIMARY KEY (group_id, asset_type)
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS visit_settlements (
        reference_id TEXT PRIMARY KEY,
        visitor_user_id TEXT NOT NULL, target_user_id TEXT NOT NULL,
        group_id INTEGER NOT NULL, pet_name TEXT NOT NULL,
        visitor_grant INTEGER NOT NULL, target_grant INTEGER NOT NULL,
        intimacy_grant INTEGER NOT NULL, created_at TEXT NOT NULL
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS minigame_settlements (
        reference_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        game_type TEXT NOT NULL, opponent_user_id TEXT NOT NULL DEFAULT '',
        pet_name TEXT NOT NULL, opponent_pet_name TEXT NOT NULL DEFAULT '',
        coin_grant INTEGER NOT NULL, experience_grant INTEGER NOT NULL,
        energy_cost INTEGER NOT NULL, outcome_payload TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS group_task_claims (
        group_id INTEGER NOT NULL, task_type TEXT NOT NULL,
        created_date TEXT NOT NULL, user_id TEXT NOT NULL,
        claimed_at TEXT NOT NULL,
        PRIMARY KEY (group_id, task_type, created_date, user_id)
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS activity_claims (
        activity_id INTEGER NOT NULL, user_id TEXT NOT NULL,
        claimed_at TEXT NOT NULL,
        PRIMARY KEY (activity_id, user_id)
    )""")
    _sync_daily_coin_cap_trigger(cursor, daily_coin_limit)
    cursor.execute("""CREATE TRIGGER IF NOT EXISTS trg_users_nonnegative_insert
        BEFORE INSERT ON users WHEN NEW.coins < 0 OR NEW.friendship_points < 0
        BEGIN SELECT RAISE(ABORT, 'negative asset balance'); END""")
    cursor.execute("""CREATE TRIGGER IF NOT EXISTS trg_users_nonnegative_update
        BEFORE UPDATE OF coins, friendship_points ON users
        WHEN NEW.coins < 0 OR NEW.friendship_points < 0
        BEGIN SELECT RAISE(ABORT, 'negative asset balance'); END""")


def _create_market_schema(cursor: sqlite3.Cursor) -> None:
    """创建交易、每日群任务和装扮所有权表。"""

    cursor.execute("""CREATE TABLE IF NOT EXISTS trade_listings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        seller_user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        item_id TEXT NOT NULL, amount INTEGER DEFAULT 1,
        price INTEGER NOT NULL, created_at TEXT, expires_at TEXT,
        is_active BOOLEAN DEFAULT 1, status TEXT DEFAULT 'active')""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS group_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL, task_type TEXT NOT NULL,
        target_value INTEGER NOT NULL, current_value INTEGER DEFAULT 0,
        reward_coins INTEGER DEFAULT 0, description TEXT DEFAULT '',
        created_date TEXT NOT NULL, is_completed BOOLEAN DEFAULT 0,
        UNIQUE (group_id, task_type, created_date))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS dress_inventory (
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        dress_item_id TEXT NOT NULL,
        PRIMARY KEY (user_id, group_id, dress_item_id))""")


def _create_auxiliary_schema(cursor: sqlite3.Cursor) -> None:
    cursor.execute("""CREATE TABLE IF NOT EXISTS daily_likes (
        user_id TEXT NOT NULL, target_user_id TEXT NOT NULL,
        group_id INTEGER NOT NULL, like_date TEXT NOT NULL,
        like_count INTEGER DEFAULT 1,
        PRIMARY KEY (user_id, target_user_id, group_id, like_date))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS title_expiry (
        user_id TEXT NOT NULL, group_id INTEGER NOT NULL,
        title TEXT NOT NULL, expires_at TEXT NOT NULL,
        PRIMARY KEY (user_id, group_id, title))""")


def _create_activity_indexes(cursor: sqlite3.Cursor) -> None:
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pet_show_votes_show_voter "
        "ON pet_show_votes(show_id, voter_user_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pet_show_votes_show_pet "
        "ON pet_show_votes(show_id, pet_user_id)"
    )
    cursor.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS uq_pet_shows_one_active_group
           ON pet_shows(group_id) WHERE is_active = 1"""
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_trade_expiry "
        "ON trade_listings(is_active, expires_at, group_id)"
    )


def initialize_schema(conn: sqlite3.Connection, *, daily_coin_limit: int) -> None:
    """创建新库或打开当前格式的数据库。"""

    cursor = conn.cursor()
    # sqlite3 模块不会为 DDL 隐式开启事务；显式 BEGIN 后建表、触发器与迁移失败时一起回滚。
    cursor.execute("BEGIN IMMEDIATE")
    try:
        stored_version = int(cursor.execute("PRAGMA user_version").fetchone()[0])
        if stored_version != CURRENT_SCHEMA_VERSION:
            if (
                stored_version
                or cursor.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
                ).fetchone()
            ):
                raise ValueError(
                    f"QingPet 数据库版本 {stored_version} 与当前版本 {CURRENT_SCHEMA_VERSION} 不符，请先离线迁移"
                )
        _create_identity_schema(cursor)
        _create_interaction_schema(cursor)
        _create_settlement_schema(cursor, daily_coin_limit)
        _create_market_schema(cursor)
        _create_indexes(cursor)
        _create_auxiliary_schema(cursor)
        _create_activity_indexes(cursor)
        cursor.execute(f"PRAGMA user_version={CURRENT_SCHEMA_VERSION}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _create_indexes(cursor: sqlite3.Cursor) -> None:
    """在所有兼容迁移完成后创建常用查询索引。"""
    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_cmd_ts_user ON command_timestamps(user_id, group_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_cmd_ts_group ON command_timestamps(group_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_op_logs ON operation_logs(group_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_date ON tasks(user_id, group_id, created_date)",
        "CREATE INDEX IF NOT EXISTS idx_pets_group ON pets(group_id)",
        "CREATE INDEX IF NOT EXISTS idx_trade_group ON trade_listings(group_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_shows_group ON pet_shows(group_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_group_tasks ON group_tasks(group_id, created_date)",
    ]
    for idx_sql in indexes:
        cursor.execute(idx_sql)
