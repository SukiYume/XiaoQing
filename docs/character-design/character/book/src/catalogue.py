# fmt: off

# 书目与图版数据。页号从封面起计，图注顺序与图版一致。
#   1. 章名、页名和五种模板供目录、页眉和阅读器共用。
#   2. 作息的起止按小时和分钟记录，色票转换为十进制印刷旁注。
# 使用：build_book.py 读取目录、图表数据和素材位置。

CHAPTERS = [
    (1,  '卷首',         'Front Matter',       '扉页、目录与标准版主立绘'),
    (5,  '人物档案',     'Profile',            '基础资料、性格底色、一周作息与生活记录'),
    (9,  '形体与表演',   'Model & Acting',     '三视图、头身比例、头部构造、表情与光色规范'),
    (15, '四季衣橱',     'Wardrobe',           '校园常服、夜观服、夏日连衣裙与日常私服扩展'),
    (21, '随身物与小黑', 'Props & Companion',  '书包日常物件、土星观测笔记与奶牛猫小黑'),
    (24, '生活空间',     'World & Spaces',     '四人间宿舍书桌、天文社天台与校园动线'),
    (27, 'Q 版与多媒介', 'Chibi & Multimedia', 'Q 版设定、Live2D 参数、像素场景与 Codex 桌宠'),
]

PAGES = [
    ('cover',            '小青',                 'Cover'),
    ('editorial-grid',   '扉页与版权',           'Half-title'),
    ('editorial-grid',   '目录',                 'Contents'),
    ('settei-annotated', '主立绘',               'Key visual'),
    ('chapter-sheet',    '人物档案',             'Profile'),
    ('editorial-grid',   '性格与说话方式',       'Voice & character'),
    ('editorial-grid',   '作息与一周安排',       'Daily schedule'),
    ('editorial-grid',   '手头的事与过往小事',   'Notes & history'),
    ('settei-annotated', '标准版三视图',         'Turnaround'),
    ('settei-annotated', '头身比例与手足细节',   'Proportion & gesture'),
    ('settei-annotated', '头部与五官结构',       'Head details'),
    ('gallery',          '九种标准表情',         'Expression chart'),
    ('settei-annotated', '常用动态与体态',       'Acting poses'),
    ('editorial-grid',   '配色与光影规范',       'Colour script'),
    ('chapter-sheet',    '四季衣橱',             'Wardrobe'),
    ('settei-annotated', '校园与夜观变体',       'Campus variations'),
    ('settei-annotated', '夏日连衣裙',           'Summer dress'),
    ('settei-annotated', '居家与日常便服',       'Casual wardrobe'),
    ('settei-annotated', '冬装与单品拆解',       'Winter & flats'),
    ('editorial-grid',   '八套服装总览',         'Outfit matrix'),
    ('chapter-sheet',    '随身物与小黑',         'Props & Companion'),
    ('editorial-grid',   '土星观测笔记',         'Observation log'),
    ('settei-annotated', '奶牛猫 · 小黑',        'Xiaohei'),
    ('chapter-sheet',    '四人间宿舍书桌',       'World & Spaces'),
    ('settei-annotated', '天文社天台',           'Observing deck'),
    ('editorial-grid',   '校园认路与人际关系',   'Campus & relations'),
    ('chapter-sheet',    'Q 版设定与三视图',     'Chibi & Multimedia'),
    ('gallery',          'Q 版表情、动态与换装', 'Chibi collection'),
    ('editorial-grid',   'Live2D 模型与参数',    'Live2D archive'),
    ('gallery',          '小青观测站场景',       'PC-98 gallery'),
    ('gallery',          'Codex 桌宠与附录',     'Sprite archive'),
    ('cover',            '封底',                 'Back cover'),
]

PLATES = [
    'cover-art', 'back-cover-vignette', 'proportion-hands-feet', 'lighting-color-script',
    'wardrobe-home-casual', 'wardrobe-winter-and-dress-back', 'wardrobe-casual-details',
    'everyday-carry-props', 'xiaohei-cat-sheet', 'scene-dorm-desk', 'scene-astro-rooftop',
]

# 只截取分镜要求的局部。坐标为原画像素，右边与下边不计入。
CROPS = {
    'front'   : ('S02', (100, 48, 430, 1012)),
    'small'   : ('Q02', (26, 154, 405, 933)),
    'coat'    : ('A06', (141, 0, 508, 1024)),
    'journal' : ('S05', (976, 516, 1513, 811)),
}

# 三视图的原稿、横向中心、颅顶和鞋底。坐标均不含呆毛和阴影。
DRESS = {
    'S08'     : ('S08',  511, 62, 1496),
    'dress'   : ('A06',  761, 62,  987),
    'profile' : ('A06', 1235, 64,  985),
}

MODELS = {
    'standard'        : '标准版 · 校园服',
    'standard-summer' : '标准版 · 星图裙',
    'chibi'           : 'Q 版 · 校园服',
    'chibi-summer'    : 'Q 版 · 星图裙',
}

COLOURS = [
    ('头发',   '898193', '烟灰紫哑光'), ('虹膜',   '649CBD', '上深下浅'),   ('皮肤',   'F4D2BC', '浅暖桃色'),
    ('开衫',   '52627C', '雾蓝针织'),   ('百褶裙', '555461', '灰紫斜纹'),   ('衬衫袜', 'F4EBDD', '暖米白棉'),
    ('结与鞋', '806457', '哑光棕/皮面'), ('旧金',   'D8AA59', '低光泽金属'), ('笔记封', '30374B', '深蓝布纹'), ('披肩',   '9EB3C8', '浅雾蓝针织'),
]

# 外圈取周四，内圈取周六。周末与工作日的其他安排见书页周历。
ORBIT = [
    [('00:30', '07:20', 0), ('07:35', '07:55', 2), ('08:00', '11:50', 1), ('11:50', '12:50', 3),
     ('14:00', '15:40', 1), ('16:10', '16:40', 2), ('17:30', '18:30', 3), ('22:30', '24:00', 4)],
    [('01:30', '10:30', 0), ('15:00', '16:00', 4), ('17:30', '18:30', 3)],
]

OUTFITS = [
    ('校园常服', '春秋 · 课间',    '雾蓝开衫 / 尖领衬衫与领结', '炭灰百褶裙', '米白短袜、乐福鞋', '标准低扎',     '常服模型'),
    ('夏季校园', '夏 · 教室',      '米白衬衫卷至肘边 / 领结',   '炭灰百褶裙', '米白短袜、乐福鞋', '标准低扎',     '图册 07'),
    ('夜间观测', '春秋 · 天台',    '深蓝连帽外套 / 衬衫与领结', '深色直筒裤', '深袜、系带短靴',   '兜帽放下',     '图册 07'),
    ('夏日连衣裙', '夏 · 外出',    '肩搭雾蓝开衫 / 米白泡泡袖', '三层连衣裙', '赤踝、玛丽珍鞋',   '双星坠',       '夏日模型'),
    ('宿舍睡衣', '四季 · 宿舍',    '星纹棉质翻领睡衣',          '同纹长裤',   '灰蓝软拖',         '发尾放松',     '本册 P18'),
    ('雨天帽衫', '春秋 · 室内',    '雾青绿帽衫 / 米白领',       '炭灰休闲裤', '米白室内鞋',       '露出侧束',     '观测站'),
    ('针织便服', '秋 · 馆藏与旅行', '麻花开衫 / 深蓝尖领与挎包', '深灰长裙',   '短袜、系带短靴',   '标准低扎',     '里斯本'),
    ('冬季防寒', '冬 · 外出',      '牛角扣大衣 / 格纹围巾',     '深色打底袜', '棕色短靴',         '侧束在围巾外', '本册 P19'),
]

# 每景从场景文件取一句，保留原标点。索引从零计。
SCENES = [
    ('campus', 'startled', 2), ('classroom', 'startled', 0), ('meal', 'startled', 0),
    ('tea', 'cross', 1), ('desk', 'cross', 2), ('club', 'sharing', 1),
    ('anime', 'startled', 0), ('rest', 'sharing', 1), ('game', 'startled', 0), ('library', 'object', 2),
]

PARAMS = [
    ('ParamEyeLTilt / ParamEyeRTilt',                '上眼睑倾斜，正值压内眼角显不满，负值压外眼角显难过。'),
    ('ParamEyeStar / ParamIrisScale',                '兴奋时切出四角星高光，吃惊缩瞳、兴奋扩瞳。'),
    ('ParamMouthO / ParamMouthPout / ParamMouthSkew', 'O 形嘴、噘嘴切换与嘴角左右偏斜。'),
    ('ParamArmLA / ParamArmRA',                      '上臂绕肩关节摆动，范围 ±20°。'),
    ('ParamForearmL / ParamForearmR',                '前臂绕肘关节转动，跨角度自动换件。'),
    ('ParamHandL / ParamHandPose',                   '左手腕摆动，切换挥手与指点手型。'),
    ('ParamPoseRead / ParamReadOpen / ParamReadLift', '切换看书姿态，控制笔记本开合与抬放高度。'),
    ('ParamBookReach',                               '笔记本从裙后滑出至腰侧交接位并收回。'),
    ('ParamAhogeMood / ParamAhoge / ParamTuft',      '呆毛随情绪竖起或下垂，发束带物理晃动。'),
    ('ParamEarring / ParamBowSway / ParamSkirt',     '星坠、领结与裙摆的物理回落与惯性摆动。'),
]

# fmt: on
