"""Run with Blender in an owned sandbox; require a selected GPU and a real render.

blender -b --factory-startup --python gpu_blender_probe.py -- --backend CUDA --output /workspace/gpu-smoke.png
"""
import argparse
import json
from pathlib import Path
import sys


def check(backend, output):
    import bpy
    output = Path(output)
    if output.exists():
        raise ValueError(f'Render output already exists: {output}. Choose a new disposable file.')
    preferences = bpy.context.preferences.addons['cycles'].preferences
    preferences.compute_device_type = backend
    preferences.refresh_devices()
    devices = [{'name': device.name, 'type': device.type, 'id': device.id} for device in preferences.devices]
    if not any(device.type == backend for device in preferences.devices):
        raise ValueError(f'Blender has no {backend} GPU: {devices}')
    for device in preferences.devices:
        device.use = device.type == backend
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'GPU'
    scene.cycles.samples = 8
    scene.render.resolution_x = scene.render.resolution_y = 64
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.filepath = str(output)
    bpy.ops.render.render(write_still=True)
    assert output.is_file() and output.stat().st_size > 100
    print('FACTORY_GPU_RENDER_VERIFIED ' + json.dumps({'backend': backend, 'cpu_enabled': False,
                                                    'devices': devices, 'image_bytes': output.stat().st_size}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', required=True, choices=['CUDA', 'OPTIX', 'HIP', 'ONEAPI'])
    parser.add_argument('--output', required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else [])
    check(args.backend, args.output)
