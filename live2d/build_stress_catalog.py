"""Build a model-specific stress catalog without modifying received assets.

PET3:model-agnostic —— 原版把「大肥鱼」文件名写死；这里改成按扩展名找，缺什么就跳过什么，
换用其他模型时也能把服务起来。
"""
import sys, json, hashlib, struct
from pathlib import Path
from model_profile import ROOT, MODEL_ROOT, PARAMS, PRIMARY, EXPRESSIONS, MOTIONS, PHYSICS, read_json


def _first(pattern, fallback=None):
    for p in sorted(MODEL_ROOT.glob(pattern)):
        try:
            return read_json(p)
        except Exception:
            continue
    return fallback if fallback is not None else {}


def build():
    settings = PHYSICS.get('PhysicsSettings', []) or []
    inputs = {i['Source']['Id'] for r in settings for i in r.get('Input', []) or []}
    outputs = {o['Destination']['Id'] for r in settings for o in r.get('Output', []) or []}
    expids = {p['Id'] for e in EXPRESSIONS.values() for p in e.get('Parameters', []) or []}
    motionids = {c['Id'] for m in MOTIONS.values() for c in m.get('Curves', []) or [] if c.get('Target') == 'Parameter'}
    model = _first('*.model3.json', {})
    vts = _first('*.vtube.json', {})
    mapping = [{k: v for k, v in p.items() if k in ['Name', 'Input', 'InputRangeLower', 'InputRangeUpper', 'OutputLive2D', 'OutputRangeLower', 'OutputRangeUpper', 'ClampInput', 'ClampOutput', 'Smoothing', 'UseBlinking', 'UseBreathing']}
               for p in vts.get('ParameterSettings', []) or []]
    hotkeys = []
    files = {p.name for p in MODEL_ROOT.rglob('*') if p.is_file()}
    for h in vts.get('Hotkeys', []) or []:
        hotkeys.append({k: h[k] for k in ['Name', 'Action', 'File', 'IsActive', 'StopsOnLastFrame'] if k in h})
        hotkeys[-1]['fileExists'] = not h.get('File') or h['File'] in files
    textures = []
    for rel in model.get('FileReferences', {}).get('Textures', []) or []:
        p = MODEL_ROOT / rel
        try:
            b = p.read_bytes()
            w, h = struct.unpack('>II', b[16:24])
            textures.append({'file': rel, 'width': w, 'height': h, 'sha256': hashlib.sha256(b).hexdigest()})
        except Exception:
            textures.append({'file': rel, 'width': None, 'height': None, 'sha256': None})
    parameters = []
    for p in PARAMS.values():
        tags = [tag for tag, ids in [('semantic', set(PRIMARY)), ('physics-input', inputs), ('physics-output', outputs), ('expression', expids), ('motion', motionids)] if p['id'] in ids]
        parameters.append({**p, 'tags': tags or ['other-rig-parameter']})
    refs = []
    for r in settings:
        for e in (r.get('Input', []) or []) + (r.get('Output', []) or []):
            pid = (e.get('Source') or e['Destination'])['Id']
            if pid not in PARAMS:
                refs.append({'type': 'physics', 'rig': r['Id'], 'id': pid})
    for name, e in EXPRESSIONS.items():
        for p in e.get('Parameters', []) or []:
            if p['Id'] not in PARAMS:
                refs.append({'type': 'expression', 'name': name, 'id': p['Id']})
    for name, m in MOTIONS.items():
        for c in m.get('Curves', []) or []:
            if c.get('Target') == 'Parameter' and c['Id'] not in PARAMS:
                refs.append({'type': 'motion', 'name': name, 'id': c['Id']})
    for m in mapping:
        if m.get('OutputLive2D') not in PARAMS:
            refs.append({'type': 'vts-mapping', 'id': m.get('OutputLive2D')})
    digest = {}
    for p in MODEL_ROOT.rglob('*'):
        if p.is_file():
            try:
                digest[str(p.relative_to(MODEL_ROOT))] = hashlib.sha256(p.read_bytes()).hexdigest()
            except Exception:
                pass
    vbridger = MODEL_ROOT / 'AdvancedARKitSettings.vbridger'
    pinned = MODEL_ROOT / 'items_pinned_to_model.json'
    result = {'parameters': parameters, 'expressions': EXPRESSIONS, 'motions': MOTIONS, 'physics': PHYSICS,
              'physicsInputs': sorted(inputs), 'physicsOutputs': sorted(outputs), 'externalPhysicsInputs': sorted(inputs - outputs),
              'vtsMappings': mapping, 'hotkeys': hotkeys, 'vtsPhysics': vts.get('PhysicsSettings', []) or [], 'textures': textures,
              'modelGroups': model.get('Groups', []) or [], 'missingReferences': refs,
              'vbridger': {'file': 'AdvancedARKitSettings.vbridger', 'status': 'opaque-format-not-executed', 'bytes': vbridger.stat().st_size if vbridger.is_file() else 0},
              'pinnedItems': (read_json(pinned) if pinned.is_file() else {}).get('Items', []) or [], 'assetHashes': digest}
    out = ROOT / 'web/data/stress-catalog.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'parameters': len(parameters), 'inputs': len(inputs), 'outputs': len(outputs), 'externalInputs': len(inputs - outputs), 'expressions': len(EXPRESSIONS), 'motions': len(MOTIONS), 'mappings': len(mapping), 'hotkeys': len(hotkeys), 'missingReferences': len(refs)}, ensure_ascii=False))
    return result


if __name__ == '__main__':
    build()
