#!/usr/bin/env bash
# 预览或同步当前 XiaoQing 工作树到生产环境。

set -Eeuo pipefail
IFS=$'\n\t'

# Git OpenSSH 的 ProxyJump 通过 SHELL 执行 POSIX 命令。
# 从 Windows PowerShell 启动脚本时，为当前同步进程使用 Bash。
if [[ "$OSTYPE" == msys* ]]; then
    export SHELL="$BASH"
fi

readonly SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly REPO_DIR="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd -P)"

# 生产目标保存在本机专用脚本中，仍可直接编辑，不需要增加命令行参数。
# 该文件由 Git 与 Docker 忽略，避免把主机名、账号和部署路径发布到仓库。
readonly LOCAL_CONFIG_FILE="$SCRIPT_DIR/sync_to_remote.local.sh"
REMOTE_HOST=""
REMOTE_DIR=""
if [[ -f "$LOCAL_CONFIG_FILE" ]]; then
    # shellcheck source=/dev/null
    source "$LOCAL_CONFIG_FILE"
fi
readonly REMOTE_HOST REMOTE_DIR

readonly SSH_BIN="ssh"
readonly RSYNC_BIN="rsync"
readonly PYTHON_BIN="${PYTHON_BIN:-python}"
readonly SENTINEL_NAME=".xiaoqing-sync-root"
readonly SENTINEL_VALUE="xiaoqing-sync-root-v1"
readonly ARXIV_MODEL_DIR="plugins/arxiv_filter/best_model"
readonly -a ARXIV_MODEL_FILES=(
    "$ARXIV_MODEL_DIR/config.json"
    "$ARXIV_MODEL_DIR/model.safetensors"
    "$ARXIV_MODEL_DIR/tokenizer.json"
    "$ARXIV_MODEL_DIR/tokenizer_config.json"
    "$ARXIV_MODEL_DIR/training_config.json"
)
readonly -a REMOTE_REQUIRED_FILES=(
    "main.py"
    "pyproject.toml"
    "config/config.json"
    "scripts/run-bot.vbs"
    "scripts/stop-bot.vbs"
    "scripts/run-bot-monitor.ps1"
    "scripts/run_process_with_rotating_logs.py"
    "${ARXIV_MODEL_FILES[@]}"
)

usage() {
    cat <<'USAGE'
用法：
  ./scripts/sync_to_remote.sh [--dry-run]
  ./scripts/sync_to_remote.sh --apply --confirm-delete [--accept-target-changes]

默认只预览。--apply 会同步当前工作树和 arXiv 运行权重，并删除远端过期源码。

同步前按生产现在的配置和本机的配置分别算出每个定时任务的推送目标群并比对。
有变化时列出来；--apply 遇到变化会拒绝同步，确认是有意的再加 --accept-target-changes。

config/config.json 随源码同步并校验；密钥、日志和运行数据独立保留。
只属于这一部署的设置（群号、定时任务的目标群、服务器地址）都写在 config/config.json，
仓库里的其他文件在生产上与仓库一致，不需要逐个保留或手工合并。
脚本不会停止或启动生产进程。

首次使用时创建 scripts/sync_to_remote.local.sh，并在其中设置：
  REMOTE_HOST="production-host"
  REMOTE_DIR="/absolute/path/to/XiaoQing"

此后可直接修改该本机文件切换目标；它不会进入 Git 或 Docker 构建上下文。
USAGE
}

die() {
    printf 'sync_to_remote.sh: %s\n' "$*" >&2
    exit 1
}

# Git Bash/Linux 通常提供 sha256sum，macOS 默认提供 shasum。OpenSSL 作为
# 最后回退。统一只输出小写摘要，供同步后的远端逐文件校验使用。
sha256_file() {
    local digest output
    local file_path="$1"

    if command -v sha256sum >/dev/null 2>&1; then
        output="$(sha256sum "$file_path")" || return
        digest="${output%% *}"
    elif command -v shasum >/dev/null 2>&1; then
        output="$(shasum -a 256 "$file_path")" || return
        digest="${output%% *}"
    elif command -v openssl >/dev/null 2>&1; then
        output="$(openssl dgst -sha256 "$file_path")" || return
        digest="${output##* }"
    else
        return 127
    fi

    [[ "$digest" =~ ^[[:xdigit:]]{64}$ ]] || return 1
    printf '%s' "$digest" | tr '[:upper:]' '[:lower:]'
    printf '\n'
}

# ---------- 参数解析与本地门禁 ----------

mode="dry-run"
confirm_delete="false"
accept_target_changes="false"
while (($#)); do
    case "$1" in
        --dry-run) mode="dry-run" ;;
        --apply) mode="apply" ;;
        --confirm-delete) confirm_delete="true" ;;
        --accept-target-changes) accept_target_changes="true" ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "unknown argument: $1" ;;
    esac
    shift
done

if [[ "$mode" == "apply" && "$confirm_delete" != "true" ]]; then
    die "--apply requires --confirm-delete"
fi
if [[ "$mode" != "apply" && "$confirm_delete" == "true" ]]; then
    die "--confirm-delete is valid only with --apply"
fi
if [[ "$mode" != "apply" && "$accept_target_changes" == "true" ]]; then
    die "--accept-target-changes is valid only with --apply"
fi
[[ -f "$REPO_DIR/$SENTINEL_NAME" ]] || die "repository sentinel is missing"
[[ "$(<"$REPO_DIR/$SENTINEL_NAME")" == "$SENTINEL_VALUE" ]] \
    || die "repository sentinel has an unexpected value"
[[ -f "$REPO_DIR/.gitignore" ]] || die "repository .gitignore is missing"
[[ -n "$REMOTE_HOST" ]] || die "REMOTE_HOST is missing in $LOCAL_CONFIG_FILE"
[[ -n "$REMOTE_DIR" ]] || die "REMOTE_DIR is missing in $LOCAL_CONFIG_FILE"
[[ "$REMOTE_HOST" != -* && "$REMOTE_HOST" =~ ^[A-Za-z0-9_.@:-]+$ ]] \
    || die "unsafe remote host"
[[ "$REMOTE_DIR" =~ ^/[A-Za-z0-9._/-]+$ && "$REMOTE_DIR" != "/" ]] \
    || die "remote directory must be a safe non-root absolute path"
[[ "$ARXIV_MODEL_DIR" =~ ^[A-Za-z0-9._/-]+$ \
    && "$ARXIV_MODEL_DIR" != /* \
    && "$ARXIV_MODEL_DIR" != *".."* ]] \
    || die "arXiv model directory must be a safe repository-relative path"
command -v "$SSH_BIN" >/dev/null || die "ssh is required"
command -v "$RSYNC_BIN" >/dev/null || die "rsync is required"
command -v "$PYTHON_BIN" >/dev/null || die "python is required to compare scheduled push targets"

required_checksums=()
for required_file in "${REMOTE_REQUIRED_FILES[@]}"; do
    local_file="$REPO_DIR/$required_file"
    [[ -f "$local_file" && ! -L "$local_file" && -s "$local_file" ]] \
        || die "required release file must be a non-empty regular file: $required_file"
    if [[ "$mode" == "apply" ]]; then
        checksum="$(sha256_file "$local_file")" \
            || die "cannot calculate SHA-256 for required release file: $required_file"
        required_checksums+=("$required_file" "$checksum")
    fi
done

# ---------- 远端根目录门禁 ----------

remote_root="$($SSH_BIN "$REMOTE_HOST" sh -s -- \
    "$REMOTE_DIR" "$SENTINEL_NAME" "$SENTINEL_VALUE" <<'REMOTE'
set -eu
remote_dir=$1
sentinel_name=$2
sentinel_value=$3

target=$(readlink -f -- "$remote_dir")
test -n "$target" && test "$target" != / && test -d "$target"
test -f "$target/$sentinel_name" \
    && test "$(cat -- "$target/$sentinel_name")" = "$sentinel_value"
printf '%s\n' "$target"
REMOTE
)"
[[ "$remote_root" =~ ^/[A-Za-z0-9._/-]+$ && "$remote_root" != "/" ]] \
    || die "remote target validation failed"

# ---------- 定时任务目标群迁移检查 ----------

# 部署配置里漏写一个任务的目标群时，任务不会停，而是改投 manifest 或 default_group_ids
# 里的群。同步前按生产现在的配置和本机要同步过去的配置分别算出每个任务的目标群，
# 有变化时列出来；--apply 默认拒绝，确认是有意的再加 --accept-target-changes。
remote_snapshot="$(mktemp)"
trap 'rm -f -- "$remote_snapshot"' EXIT
"$SSH_BIN" "$REMOTE_HOST" sh -s -- "$remote_root" >"$remote_snapshot" <<'REMOTE' \
    || die "cannot read remote schedule configuration"
set -eu
cd -- "$1"
for file in config/config.json plugins/*/plugin.json; do
    test -f "$file" || continue
    printf '%s\000' "$file"
    cat -- "$file"
    printf '\000'
done
REMOTE
targets_status=0
"$PYTHON_BIN" "$REPO_DIR/scripts/check_schedule_targets.py" \
    --remote-snapshot "$remote_snapshot" --root "$REPO_DIR" || targets_status=$?
case "$targets_status" in
    0) ;;
    1)
        if [[ "$mode" == "apply" && "$accept_target_changes" != "true" ]]; then
            die "scheduled push targets would change; fix config/config.json or rerun with --accept-target-changes"
        fi
        ;;
    *) die "cannot compare scheduled push targets" ;;
esac

# ---------- rsync 规则与执行 ----------

# `P` 只保护接收端删除，不能阻止同名本地文件上传。这里使用 `-` 排除规则，
# 在未启用 --delete-excluded 时同时做到“发送端不上传、接收端不删除”。显式
# 规则放在 .gitignore 之前，确保生产运行态目录不受本地忽略文件变化影响。
rsync_args=(
    -a
    --checksum
    --human-readable
    --itemize-changes
    --delete-delay
    --delay-updates
    --partial
    --filter='- /.git/***'
    --filter='+ /config/config.json'
    --filter='- /config/secrets.json'
    --filter='- /logs/***'
    --filter='- /test_reports/runs/***'
    --filter='- /data/***'
    --filter='- /.address-migration.lock'
    --filter='- /plugins/*/cache/***'
    --filter='- /plugins/*/backups/***'
    --filter='- /plugins/*/exports/***'
)
rsync_args+=(
    --include='/.env.example'
    --include='/.env.*.example'
    --include="/$ARXIV_MODEL_DIR/***"
    --exclude-from="$REPO_DIR/.gitignore"
)

source_dir="${REPO_DIR%/}/"
target="${REMOTE_HOST}:${remote_root%/}/"
if [[ "$mode" == "dry-run" ]]; then
    rsync_args+=(--dry-run)
    printf 'Dry run: %s -> %s\n' "$source_dir" "$target"
else
    rsync_args+=(--info=progress2)
    printf 'Applying sync: %s -> %s\n' "$source_dir" "$target"
fi
printf 'Required release asset: %s\n' "$ARXIV_MODEL_DIR"
"$RSYNC_BIN" "${rsync_args[@]}" "$source_dir" "$target"

if [[ "$mode" == "dry-run" ]]; then
    printf 'Dry run complete; no remote files were changed.\n'
    exit 0
fi

# ---------- 同步后完整性校验 ----------

"$SSH_BIN" "$REMOTE_HOST" sh -s -- \
    "$remote_root" "${required_checksums[@]}" <<'REMOTE'
set -eu
target=$1
shift
cd "$target"

sha256_file() {
    file_path=$1
    if command -v sha256sum >/dev/null 2>&1; then
        output=$(sha256sum "$file_path") || return
        digest=${output%% *}
    elif command -v shasum >/dev/null 2>&1; then
        output=$(shasum -a 256 "$file_path") || return
        digest=${output%% *}
    elif command -v openssl >/dev/null 2>&1; then
        output=$(openssl dgst -sha256 "$file_path") || return
        digest=${output##* }
    else
        return 127
    fi
    printf '%s' "$digest" | tr '[:upper:]' '[:lower:]'
    printf '\n'
}

while test "$#" -gt 0; do
    test "$#" -ge 2 || {
        printf 'invalid remote verification arguments\n' >&2
        exit 1
    }
    required_file=$1
    expected_checksum=$2
    shift 2

    case "$required_file" in
        /*|*..*)
            printf 'unsafe remote release path: %s\n' "$required_file" >&2
            exit 1
            ;;
    esac
    if ! test -f "$required_file" || test -L "$required_file" || ! test -s "$required_file"; then
        printf 'remote release file is not a non-empty regular file: %s\n' "$required_file" >&2
        exit 1
    fi
    actual_checksum=$(sha256_file "$required_file") || {
        printf 'cannot calculate remote SHA-256: %s\n' "$required_file" >&2
        exit 1
    }
    if test "$actual_checksum" != "$expected_checksum"; then
        printf 'remote release checksum mismatch: %s\n' "$required_file" >&2
        exit 1
    fi
done
REMOTE

printf 'Sync complete; required remote code and arXiv model SHA-256 checks passed.\n'
printf 'Production processes were not stopped or started.\n'
