"""Read-only catalog of the model in L2D_MODEL_DIR.

PET3:model-agnostic —— 原版把「大肥鱼」的文件名写死；现在改为按扩展名在模型目录里找，
找不到就降级成空表，保证换任何模型都能起服务。对大肥鱼目录结果与原版一致。
"""
from pathlib import Path
import json
import os

ROOT = Path(__file__).resolve().parent
BUNDLED_MODEL = ROOT/'model'/'DeepSeek'
MODEL_ROOT = Path(os.getenv('L2D_MODEL_DIR') or (BUNDLED_MODEL if BUNDLED_MODEL.is_dir() else ROOT.parent / 'DeepSeek-L2D' / 'DeepSeek免费公皮' / 'DeepSeek')).resolve()
def read_json(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))

def _find(pattern):
    """按扩展名取模型目录里的第一个文件（排序稳定）。"""
    hits = sorted(MODEL_ROOT.glob(pattern))
    return hits[0] if hits else None

def _load_json(pattern, fallback):
    p = _find(pattern)
    if not p:
        return fallback
    try:
        return read_json(p)
    except Exception:
        return fallback

# 大肥鱼的 core 清单只作“参考参数表”；换模型时用它补 min/max/default，缺的按 -1..1 兜底
try:
    CORE = read_json(ROOT / 'core-inventory.json')
except Exception:
    CORE = {'parameters': [], 'parameterCount': 0, 'partCount': 0, 'drawableCount': 0}
PARAMS = {p['id']: dict(p) for p in CORE.get('parameters', [])}

DISPLAY = _load_json('*.cdi3.json', {'Parameters': []})
for item in DISPLAY.get('Parameters', []):
    pid = item.get('Id')
    if not pid:
        continue
    slot = PARAMS.setdefault(pid, {'id': pid, 'min': -1.0, 'max': 1.0, 'default': 0.0})
    slot['name'] = item.get('Name', pid)

_exp_dir = MODEL_ROOT/'Exp3'
_exp_files = sorted(_exp_dir.glob('*.json')) if _exp_dir.is_dir() else sorted(MODEL_ROOT.glob('*.exp3.json'))
EXPRESSIONS = {}
for p in _exp_files:
    try:
        EXPRESSIONS[p.name.removesuffix('.exp3.json').removesuffix('.json')] = read_json(p)
    except Exception:
        pass

_motion_dir = MODEL_ROOT/'Animation'
MOTIONS = {}
if _motion_dir.is_dir():
    for p in sorted(_motion_dir.glob('*.json')):
        try:
            MOTIONS[p.name.removesuffix('.motion3.json').removesuffix('.json')] = read_json(p)
        except Exception:
            pass

PHYSICS = _load_json('*.physics3.json', {'PhysicsSettings': []})
VTS = _load_json('*.vtube.json', {'ParameterSettings': []})

PRIMARY = ['AngleX','AngleY','AngleZ','PositionX','PositionY','PositionZ','LeanInput',
           'ParamEyeBallX','ParamEyeBallY','ParamEyeLOpen','ParamEyeROpen','ParamMouthForm','ParamMouthOpenY',
           'EyeSmile','MouthSmile_L','MouthSmile_R','ParamBrowLY','ParamBrowRY',
           'BrowInnerUp','CheeckPuff','JawOpen','ParamBreath',
           'Mouthpucker','MouthFunnel','MouthX','MouthPressLipOpen','MouthPuckerWiden',
           'REyeSquint','LEyeSquint','TongueOut','NoseNeer','MouthRollUpper','MouthRollLower']

_GESTURE_DEFS = {
    'hand_on_chest': {'label':'抚胸致意', 'enter':'默认手切举手', 'exit':'举手切默认手'},
    'point': {'label':'竖起食指', 'enter':'竖手指切出来动画', 'exit':'竖手指切回默认'},
    'grass': {'label':'拿起狗尾草', 'enter':'狗尾草切换出来', 'exit':'狗尾草切回默认手'},
}
GESTURE_JOINTS = {
    'hand_on_chest': {'upperArm':'Param62','perspective':'Param59','forearm':'Param60','wrist':'Param61'},
    'point': {'upperArm':'Param36','perspective':'Param39','forearm':'Param41','wrist':'Param42','finger':'Param43'},
    'grass': {'upperArm':'Param36','perspective':'Param39','forearm':'Param41','wrist':'Param42'},
}
# 只有动作文件齐备的手势才保留（缺少 Animation 目录时全部降级为空）
GESTURES = {}
for gid, g in _GESTURE_DEFS.items():
    if g['enter'] in MOTIONS and g['exit'] in MOTIONS:
        GESTURES[gid] = g
GESTURE_JOINTS = {k: v for k, v in GESTURE_JOINTS.items() if k in GESTURES}

def _param_info(pid):
    p = PARAMS.get(pid) or {'min': -1.0, 'max': 1.0, 'default': 0.0}
    return [p.get('min', -1.0), p.get('max', 1.0)]

ACTION_SCHEMA = {
    'trajectory': {'frames':'2..60 个 {time, values}；time 为动作内秒数，间隔至少 0.08 秒，距首尾至少 0.15 秒；每帧相同的 1..12 个语义输入', 'note':'连续多轴表演；中间不强制回正，首尾自动回到默认值；参数权限与 pose 相同'},
    'look': {'direction':['left','right','up','down','center'], 'note':'左右以观众屏幕为准；视线先于头部'},
    'nod': {'count':'1..4', 'note':'点头带预备、两次轻微幅度变化与回正'},
    'shake_head': {'count':'1..4', 'note':'温和左右摇头'},
    'tilt': {'direction':['left','right'], 'note':'侧倾头部，身体轻微反向平衡'},
    'smile': {'note':'嘴角、眼型与眼睑一起变化'},
    'blink': {'side':['both','left','right'], 'count':'1..4'},
    'expression': {'name': list(EXPRESSIONS), 'layer':['exclusive','overlay'], 'note':'运行时对基础值应用 Add/Multiply/Overwrite；默认独占。overlay 仅允许与语义输入轨迹叠加，不能覆盖原生手势或另一表情'},
    'gesture': {'name': list(GESTURES), 'joints':GESTURE_JOINTS, 'accents':'可选 0..12 段 {at,duration,values:{joint:value}}；时间相对手势起点，仅在进入结束与退出开始之间；值 -1..1', 'note':'使用作者原动作进入与退出；关节变化仅限该手势有效姿态，自动收回'},
    'talk': {'note':'仅口型节奏，不生成语音或音频'},
    'pose': {'values': {p: _param_info(p) for p in PRIMARY if p != 'ParamBreath'}, 'note':'只允许语义输入参数；不能直接写物理输出'},
}

def model_title():
    p = _find('*.model3.json')
    return p.name.removesuffix('.model3.json') if p else 'unknown'

def capabilities():
    return {'model': model_title(), 'bridgeVersion': '1.3.0',
            'counts':{ 'parameters':len(PARAMS), 'parts':CORE.get('partCount', 0), 'drawables':CORE.get('drawableCount', 0),
                       'physics':len(PHYSICS.get('PhysicsSettings', []) or []), 'motions':len(MOTIONS), 'expressions':len(EXPRESSIONS)},
            'actions':ACTION_SCHEMA, 'gestures':GESTURES,
            'driverStages':['idle','gaze','motion','blink','expression','commit','author-physics','render'],
            'planSchema':{'version':1,'intent':'用户原始自然语言','summary':'动作说明','actions':[{'kind':'nod','at':0,'duration':2.5,'strength':0.55,'count':2}]},
            'timing':{'at':'seconds >=0','duration':'seconds 0.2..20','strength':'0..1','maxPlanSeconds':60,'maxActions':24},
            'unsupported':['没有自由行走、跑步、转身等完整骨骼动画；不可声称已执行这些动作','没有 TTS / 语音识别','自由文本需通过已配置的 DSH/OpenAI 兼容服务或外部 Agent 编排'],
            'parameters':[PARAMS[p] for p in PRIMARY if p in PARAMS],
            'experimentalInputs':{'ids':['NoseNeer','MouthRollUpper','MouthRollLower'], 'note':'作者配置存在，但 neutral/talk/turned 三种 Core 几何探测未发现可见变化；不保证有表演效果'},
            'source':'见模型目录内的说明文件'}

def write_profile():
    folder = ROOT/'web'/'data'
    folder.mkdir(parents=True, exist_ok=True)
    output_ids={o['Destination']['Id'] for s in PHYSICS.get('PhysicsSettings', []) or [] for o in s.get('Output', [])}
    gesture_ids=set()
    for g in GESTURES.values():
        for mode in ['enter','exit']:
            for c in MOTIONS.get(g.get(mode, ''), {}).get('Curves', []) or []:
                if c.get('Target') == 'Parameter':
                    gesture_ids.add(c['Id'])
    expression_ids={p['Id'] for e in EXPRESSIONS.values() for p in e.get('Parameters', []) or []}
    catalog={id:{'owner':'author-physics' if id in output_ids else 'semantic' if id in PRIMARY else 'native-gesture' if id in gesture_ids else 'author-expression' if id in expression_ids else 'unmapped',
                 'min':p.get('min', -1.0),'max':p.get('max', 1.0),'default':p.get('default', 0.0)} for id,p in PARAMS.items()}
    profile = {**capabilities(), 'allParameters':list(PARAMS.values()),'idleMotion':MOTIONS.get('IDLE'),
               'controlCatalog':catalog,'vtsMappings':VTS.get('ParameterSettings', []),
               'physicsInputIds':sorted({i['Source']['Id'] for s in PHYSICS.get('PhysicsSettings', []) or [] for i in s.get('Input', [])}),
               'physicsOutputIds':sorted({o['Destination']['Id'] for s in PHYSICS.get('PhysicsSettings', []) or [] for o in s.get('Output', [])})}
    (folder/'model-profile.json').write_text(json.dumps(profile,ensure_ascii=False),encoding='utf-8')
    return profile

if __name__ == '__main__':
    p=write_profile()
    print(json.dumps(p['counts'],ensure_ascii=False))
