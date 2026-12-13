"""Render one pixel with a hardware Mesa EGL context inside a GPU sandbox.

Requires libegl1, libegl-mesa0, libgl1-mesa-dri and libgles2. Software renderers
fail explicitly; a device file alone does not satisfy this check.
"""
import ctypes as c
import json
import os


def check():
    os.environ['__EGL_VENDOR_LIBRARY_FILENAMES'] = '/usr/share/glvnd/egl_vendor.d/50_mesa.json'
    os.environ['LIBGL_ALWAYS_SOFTWARE'] = 'false'
    egl = c.CDLL('libEGL.so.1')
    gl = c.CDLL('libGLESv2.so.2')
    pointer = c.c_void_p
    integer = c.c_int

    def function(library, name, result, *arguments):
        value = getattr(library, name)
        value.restype = result
        value.argtypes = arguments
        return value

    get_proc = function(egl, 'eglGetProcAddress', pointer, c.c_char_p)
    address = get_proc(b'eglGetPlatformDisplayEXT')
    assert address, 'EGL_EXT_platform_base is unavailable'
    display = c.CFUNCTYPE(pointer, c.c_uint, pointer, c.POINTER(integer))(address)(0x31DD, None, None)
    assert display, 'Cannot open a surfaceless EGL display'
    major, minor = integer(), integer()
    assert function(egl, 'eglInitialize', c.c_uint, pointer, c.POINTER(integer), c.POINTER(integer))(display, c.byref(major), c.byref(minor))
    try:
        assert function(egl, 'eglBindAPI', c.c_uint, c.c_uint)(0x30A0)
        attributes = (integer * 13)(0x3033, 1, 0x3040, 4, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8, 0x3038)
        config, count = pointer(), integer()
        assert function(egl, 'eglChooseConfig', c.c_uint, pointer, c.POINTER(integer), c.POINTER(pointer), integer, c.POINTER(integer))(
            display, attributes, c.byref(config), 1, c.byref(count)) and count.value
        size = (integer * 5)(0x3057, 1, 0x3056, 1, 0x3038)
        surface = function(egl, 'eglCreatePbufferSurface', pointer, pointer, pointer, c.POINTER(integer))(display, config, size)
        assert surface, 'Cannot create EGL pixel buffer'
        version = (integer * 3)(0x3098, 2, 0x3038)
        context = function(egl, 'eglCreateContext', pointer, pointer, pointer, pointer, c.POINTER(integer))(display, config, None, version)
        assert context, 'Cannot create GLES context'
        assert function(egl, 'eglMakeCurrent', c.c_uint, pointer, pointer, pointer, pointer)(display, surface, surface, context)
        renderer = function(gl, 'glGetString', c.c_char_p, c.c_uint)(0x1F01).decode()
        assert not any(name in renderer.lower() for name in ('llvmpipe', 'softpipe', 'software', 'swrast')), renderer
        function(gl, 'glClearColor', None, c.c_float, c.c_float, c.c_float, c.c_float)(0.2, 0.4, 0.6, 1.0)
        function(gl, 'glClear', None, c.c_uint)(0x4000)
        pixel = (c.c_ubyte * 4)()
        function(gl, 'glReadPixels', None, integer, integer, integer, integer, c.c_uint, c.c_uint, pointer)(0, 0, 1, 1, 0x1908, 0x1401, pixel)
        assert list(pixel) == [51, 102, 153, 255], list(pixel)
        assert function(gl, 'glGetError', c.c_uint)() == 0
        print('FACTORY_GPU_EGL_VERIFIED ' + json.dumps({'renderer': renderer, 'pixel': list(pixel), 'egl': [major.value, minor.value]}))
    finally:
        function(egl, 'eglTerminate', c.c_uint, pointer)(display)


if __name__ == '__main__':
    check()
