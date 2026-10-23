"""Optional per-project output map; absent maps retain flat output behavior."""
import json
from pathlib import Path

EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp')


def load_layout(root):
    root = Path(root).resolve()
    file = root / 'image-layout.json'
    if not file.exists():
        return None
    data = json.loads(file.read_text(encoding='utf-8-sig'))
    if data.get('version') != 1 or not isinstance(data.get('paths'), dict):
        raise ValueError('Unsupported image layout')
    for tag, relative in data['paths'].items():
        if not isinstance(tag, str) or not isinstance(relative, str):
            raise ValueError('Invalid image layout entry')
        target = root / relative
        if Path(relative).is_absolute() or not target.resolve().is_relative_to(root):
            raise ValueError('Image layout escapes output root')
    return data['paths']


def output_dir(root, tag, layout):
    if layout is None:
        return Path(root)
    if tag not in layout:
        raise ValueError('Tag missing from image layout')
    return Path(root) / layout[tag]


def base_image(root, tag, layout):
    if layout is None:
        file = Path(root) / (tag + '.png')
        return file if file.is_file() else None
    folder = output_dir(root, tag, layout)
    matches = [folder / (tag + ext) for ext in EXTENSIONS if (folder / (tag + ext)).is_file()]
    if len(matches) > 1:
        raise ValueError('Ambiguous base image tag')
    return matches[0] if matches else None
