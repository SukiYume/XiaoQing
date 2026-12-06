# fmt: off

# 运行壳配置：由绑定数据和导出的 model3 写出网页查看器 / 桌宠读的 viewer.json 与 VTube Studio 读的
# xiaoqing.vtube.json。rig.py 导出运行包之后调用，这里不访问 Cubism。
#   viewer.json：取景框、点击区域（每个可绘制对象归头或身体）、视线中心与范围、待机组、随机动作组、点击反应、
#                睡眠与醒来、看书这类动作的停留段、菜单里动作和表情的中文名；只列运行包里实际有的动作组和表情。
#   xiaoqing.vtube.json：VTube Studio 1.35 自己写出的格式，面捕输入映射到模型有的参数，待机动作，
#                动作与表情的快捷键。VTube Studio 保存模型时会重写它；没有它时 VTube Studio 自己生成一份。

import uuid
from itertools import pairwise
from pathlib import Path

SCREEN_BUTTONS = 7       # VTube Studio 1.35 的屏幕按钮最多 7 个，再多它建快捷键面板时出错；其余快捷键只留键盘键
VTS_SUFFIX     = '_vts'  # VTube Studio 专用的动作、表情变体的文件名后缀（运行包里的裸文件名不能重名）
# 动作、表情快捷键依次用的键（VTube Studio 认的键名：主键盘数字 N0–N9、小键盘 Numpad0–Numpad9、F1–F13）
MOTION_KEYS     = [f'N{i}' for i in (*range(1, 10), 0)] + [f'Numpad{i}' for i in (*range(1, 10), 0)]
EXPRESSION_KEYS = [f'F{i}' for i in range(1, 14)]

# 快捷键里用不到的 Twitch 触发，全部关闭（VTube Studio 写出的每个快捷键都带这一段）
TWITCH_OFF = {
    "Active": False, "CooldownActive": False, "CooldownSeconds": 30.0, "ResetActive": False, "HideModelResetDialog": False,
    "Active_GiftSubTrigger": False, "Active_BitTrigger": False, "Active_RedeemTrigger": False, "Active_PowerUpTrigger": False,
    "Active_TextCommandTrigger": False, "Active_SubTrigger": False, "Active_FollowTrigger": False, "Active_RaidTrigger": False,
    "Active_ShoutoutTrigger": False, "Active_AdbreakTrigger": False, "Trigger_TextCommandTrigger": "", "Trigger_Redeem_Name": "",
    "Trigger_Redeem_ID": "", "Trigger_PowerUp_Name": "", "Trigger_PowerUp_ID": "", "UseTextTriggerUserTypeRestriction": False,
    "RestrictTextTriggerTo": {"Allowed_You": True, "Allowed_Subs": False, "Allowed_Mods": False, "Allowed_VIPs": False,
                              "Allowed_Artists": False, "Allowed_UserNames": False, "UserNames": [], "Allowed_UserIDs": False,
                              "UserIDs": []},
    "AllowRepeatedFollow": False, "Trigger_GiftSubTrigger": {"Min": 1.0, "Max": 100.0},
    "Trigger_BitTrigger" : {"Min": 100.0, "Max": 3000.0},
}


# VTube Studio 用的变体文件名：wave.motion3.json → wave_vts.motion3.json
def vts_file(file):

    stem, rest = file.split('.', 1)

    return f'{stem}{VTS_SUFFIX}.{rest}'


# 写了 leave 的动作（看书）的停留段，秒：动作里唯一的阶梯曲线把一套件换上（From）、换回（Until）的时刻，以及
# performance.json 写的离开帧 leave（停留中被打断时从这里接着放，把件收好再走），leave 须在两者之间
#   name, motion : performance.json 的一个动作（名字用于报错）；fps : 帧率
def hold(name, motion, fps):

    steps = [keys for keys in motion['curves'].values() if any(kind == 'step' for *_, kind in keys)]
    if len(steps) != 1:
        raise ValueError(f'{name}: 写了 leave 的动作要有且只有一条阶梯曲线，有 {len(steps)} 条')
    changes = [b[0] for a, b in pairwise(steps[0]) if a[1] != b[1]]
    if len(changes) != 2:
        raise ValueError(f'{name}: 阶梯曲线要换上一次、换回一次，跳变在 {changes}')
    on, off = changes
    if not on < motion['leave'] < off:
        raise ValueError(f'{name}: leave {motion["leave"]} 不在换上 {on} 与换回 {off} 之间')

    return {'From': on / fps, 'Leave': motion['leave'] / fps, 'Until': off / fps}


# viewer.json
#   frames      : 版本数据的取景框
#   look        : 视线中心（头中心，画布像素）
#   show        : performance.json
#   model3      : 导出并补好眨眼/口型组的 model3（读其中实际登记的动作组和表情）
#   hit_areas   : {区域名: [可绘制对象 ID]}
def viewer(frames, look, show, model3, hit_areas):

    groups      = model3['FileReferences']['Motions']
    expressions = [e['Name'] for e in model3['FileReferences']['Expressions']]
    behaviour   = show['behaviour']
    full        = frames['full']

    # 点击反应和睡眠只保留运行包里有的动作和表情，缺动作时只换表情
    tap   = {area: {'Motion': t['motion'] if t['motion'] in groups else None, 'Expressions': [e for e in t['expressions'] if e in expressions], 'Seconds': t['seconds']}
             for area, t in behaviour['tap'].items()}
    sleep = behaviour['sleep']

    # 每组每个动作的停留段（与 Labels.Motions 一一对应，没有 leave 的动作为 null），没有这种动作的组不写
    members = {g: {name: m for name, m in show['motions'].items() if m['group'] == g} for g in groups}
    holds   = {g: [hold(name, m, show['fps']) if 'leave' in m else None for name, m in ms.items()]
               for g, ms in members.items() if any('leave' in m for m in ms.values())}

    return {
        'Frames'     : frames,
        'HitAreas'   : hit_areas,
        'LookCenter' : look,
        'LookReach'  : full[3] - full[1],  # 光标离视线中心一个全身高时头转到尽头
        'Idle'       : behaviour['idle'],
        'Actions'    : [g for g in behaviour['actions'] if g in groups],
        'Tap'        : tap,
        'Sleep'      : {'Motion': sleep['motion'] if sleep['motion'] in groups else None, 'Expression': sleep['expression'] if sleep['expression'] in expressions else None},
        'Wake'       : behaviour['wake'] if behaviour['wake'] in groups else None,
        'Holds'      : holds,
        'Labels'     : {'Motions': {g: [m['label'] for m in ms.values()] for g, ms in members.items()},
                        'Expressions': {name: show['expressions'][name]['label'] for name in expressions}},
    }


# VTube Studio 的一个快捷键：样例模型快捷键的全部字段，可选功能都关
def hotkey(edition, name, action, file, key, button):

    return {
        "HotkeyID": uuid.uuid5(uuid.NAMESPACE_URL, f"xiaoqing/{edition}/{name}").hex, "Name": name, "Action": action,
        "File": file, "Folder": "", "AutoCreated": False, "Position": {"X": 0.0, "Y": 0.0, "Z": 0.0, "Rotation": 0.0},
        "ColorOverlay": {"On": False, "IsStaticColor": False, "Display": -1, "WindowName": "", "IncludeLeft": False,
                         "IncludeMid": False, "IncludeRight": False, "BaseValue": 0, "OverlayValue": 0, "Smoothing": 0,
                         "IncludeItems": False, "StaticColor": {"r": 0.0, "g": 0.0, "b": 0.0, "a": 1.0}},
        "ColorScreenMultiplyPreset": {"ArtMeshMultiplyAndScreenColors": []},
        "HandGestureSettings": {"GestureLeft": "", "GestureRight": "", "GestureCombinator": "AND", "AllowMirroredGesture": False,
                                "DeactivateExpWhenGestureNotDetected": False, "SecondsUntilDetection": 0.5, "SecondsDetected": 0.0,
                                "PercentDetected": 0.0},
        "LoadModelSettings": {"LoadAtCurrentPosition": True},
        "TwitchTriggers": TWITCH_OFF,
        "Triggers": {"Trigger1": key, "Trigger2": "", "Trigger3": "", "ScreenButton": button if button <= SCREEN_BUTTONS else -1},
        "SoundConfig": {"SoundActive": False, "StopWhenInactive": False, "StopFadeOutSeconds": 2.0, "SoundSlots": []},
        "IsGlobal": True, "IsActive": True, "Minimized": False, "StopsOnLastFrame": False, "DeactivateAfterKeyUp": False,
        "OnlyLoadOneRandomItem": False, "DeactivateAfterSeconds": False, "DeactivateAfterSecondsAmount": 10.0,
        "FadeSecondsAmount": 0.5, "OnScreenHotkeyColor": {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0},
    }


# xiaoqing.vtube.json
#   name, edition : 在 VTube Studio 里显示的模型名、版本名（模型 ID 由它派生，重建不变）
#   model3        : 导出的 model3；params : 模型里有的参数 ID
#   variants      : {登记的动作/表情文件名: 运行包里给 VTube Studio 的变体文件名}，有变体的快捷键指向变体
#   options       : 该版直播用的待机、整体位移和输入平滑设置
def vtube(name, edition, model3, params, show, variants, options=None):

    options  = options or {}
    groups   = model3['FileReferences']['Motions']
    all_idle = [Path(e['File']).name for e in groups.get(show['behaviour']['idle'], [])]
    idle     = all_idle if options.get('play_idle', True) else []
    x, y, z    = options.get('position_amount', [6, 8, 11])
    smooth = options.get('smoothing', {})
    saved  = options.get('saved_position', {})
    px, py, pz = [float(v) for v in saved.get('position', [0.0, 0.0, 0.0])]
    scale      = saved.get('scale', 1.0)
    sx, sy, sz = [float(v) for v in (scale if isinstance(scale, list) else [scale, scale, scale])]

    # 动作快捷键按 performance.json 的顺序（待机组除外）依次取 MOTION_KEYS，表情依次取 EXPRESSION_KEYS；
    # 什么都不改的表情（每行都是加 0 或乘 1）是“取消全部表情”的键
    labels      = {f'{key}.motion3.json': m['label'] for key, m in show['motions'].items()}
    motions     = [Path(e['File']).name for g, entries in groups.items() if g != show['behaviour']['idle'] for e in entries]
    expressions = model3['FileReferences']['Expressions']
    if len(motions) > len(MOTION_KEYS) or len(expressions) > len(EXPRESSION_KEYS):
        raise ValueError(f'快捷键不够：{len(motions)} 个动作、{len(expressions)} 个表情')
    hotkeys     = [hotkey(edition, labels[f], 'TriggerAnimation', variants.get(f, f), key, i + 1) for i, (f, key) in enumerate(zip(motions, MOTION_KEYS, strict=False))]
    for e, key in zip(expressions, EXPRESSION_KEYS, strict=False):
        shown        = show['expressions'][e['Name']]
        blank        = all(value == {'Add': 0, 'Multiply': 1}.get(blend) for _, value, blend in shown['parameters'])
        exp_name     = Path(e['File']).name
        action, path = ('RemoveAllExpressions', '') if blank else ('ToggleExpression', variants.get(exp_name, exp_name))
        hotkeys.append(hotkey(edition, shown['label'], action, path, key, len(hotkeys) + 1))

    tracking = [{"Folder": "", "Name": f"{source} → {output}", "Input": source, "InputRangeLower": float(given[0]),
                 "InputRangeUpper": float(given[1]), "OutputRangeLower": float(out[0]), "OutputRangeUpper": float(out[1]),
                 "ClampInput": False, "ClampOutput": False, "UseBlinking": False, "UseBreathing": False,
                 "OutputLive2D": output, "Smoothing": smooth.get(source, smoothing), "Minimized": False}
                for source, output, given, out, smoothing in show['tracking'] if output in params]
    # VTube Studio 原生自动呼吸：不依赖待机动画曲线，避免和头身面捕打架
    if 'ParamBreath' in params:
        tracking.append({"Folder": "", "Name": "AutoBreath → ParamBreath", "Input": "", "InputRangeLower": 0.0,
                         "InputRangeUpper": 1.0, "OutputRangeLower": 0.0, "OutputRangeUpper": 1.0,
                         "ClampInput": False, "ClampOutput": False, "UseBlinking": False, "UseBreathing": True,
                         "OutputLive2D": "ParamBreath", "Smoothing": 0, "Minimized": False})

    return {
        "Version": 1, "Name": name, "ModelID": uuid.uuid5(uuid.NAMESPACE_URL, f"xiaoqing/{edition}").hex,
        "FileReferences": {"Icon": "icon.png", "Model": "xiaoqing.model3.json",
                           "IdleAnimation": idle[0] if idle else "",
                           "IdleAnimationWhenTrackingLost": idle[1] if len(idle) > 1 else (all_idle[0] if all_idle else "")},
        "ModelSaveMetadata": {"LastSavedVTubeStudioVersion": "1.35.10", "LastSavedPlatform": "Steam", "LastSavedDateUTC": "",
                              "LastSavedDateLocalTime": "", "LastSavedDateUnixMillisecondTimestamp": "0", "TotalSaveCount": 0},
        "SavedModelPosition": {"Position": {"x": px, "y": py, "z": pz}, "Rotation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0},
                               "Scale": {"x": sx, "y": sy, "z": sz}},
        "ModelPositionMovement": {"Use": any((x, y, z)), "X": x, "Y": y, "Z": z, "SmoothingX": 10, "SmoothingY": 10, "SmoothingZ": 10},
        "ItemSettings": {"OnlyMoveWhenPinned": False, "AllowNormalHotkeyTriggers": True, "Multiplier_HeadAngleX": 1.0,
                         "Multiplier_HeadAngleY": 1.0, "Multiplier_HeadAngleZ": 1.0, "Shift_HeadAngleX": 0.0, "Shift_HeadAngleY": 0.0,
                         "Smoothing_HeadAngleX": 15.0, "Smoothing_HeadAngleY": 15.0, "Smoothing_HeadAngleZ": 15.0},
        "PhysicsSettings": {"Use": True, "UseLegacyPhysics": False, "Live2DPhysicsFPS": 3, "PhysicsStrength": 50,
                            "WindStrength": 0, "DraggingPhysicsStrength": 40},
        "GeneralSettings": {"ModelVolume": 90, "TimeUntilTrackingLostIdleAnimation": 2.0, "WorkshopSharingForbidden": True,
                            "EnableExpressionSaving": False},
        "ParameterSettings": tracking,
        "Hotkeys": hotkeys,
        "HotkeySettings": {"UseOnScreenHotkeys": True, "UseKeyboardHotkeys": True, "SendOnScreenHotkeysToPC": True,
                           "OnScreenHotkeyAlpha": 90},
        "ArtMeshDetails": {"ArtMeshesExcludedFromPinning": [], "ArtMeshesThatDeleteItemsOnDrop": [],
                           "ArtMeshSceneLightingMultipliers": [], "ArtMeshMultiplyAndScreenColors": [], "ModelArtMeshGroups": []},
        "ParameterCustomization": {"ParametersExcludedFromVNetSmoothing": [], "SoundTriggers": []},
        "PhysicsCustomizationSettings": {"PhysicsMultipliersPerPhysicsGroup": [], "WindMultipliersPerPhysicsGroup": [],
                                         "DraggingPhysicsMultipliersPerPhysicsGroup": []},
        "FolderInfo": {"HotkeyFolders": [], "ConfigItemFolders": []},
        "UserCustomization": {"PreferredLanguageSetBy": "", "PreferredLanguage": "", "AvailableLanguages": [], "UserParamFolderInfo": [],
                              "UserParamInfo": []},
        "SavedActiveExpressions": [],
        "ModelFolder"           : "<VTS_MODEL_BASE_PATH_PLACEHOLDER>",
    }


# fmt: on
