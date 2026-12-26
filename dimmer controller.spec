# -*- mode: python ; coding: utf-8 -*-

a = Analysis(['dimmer controller.py'],
             datas=[('icon.ico', '.')])
pyz = PYZ(a.pure)
exe = EXE(pyz,
          a.scripts,
          a.binaries,
          a.datas,
          name='dimmer controller',
          upx=True,
          console=False,
          version='file_version_info.txt',
          icon='icon.ico')
