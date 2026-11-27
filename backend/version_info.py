# Ресурс версии exe (Проводник → Свойства → Подробно). Числовая версия
# синхронизируется с config.APP_VERSION при каждом релизе (docs/RELEASE.md).
VSVersionInfo(
  ffi=FixedFileInfo(filevers=(0, 9, 11, 0), prodvers=(0, 9, 11, 0),
                    mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable("040904B0", [
        StringStruct("ProductName", "OctoRender"),
        StringStruct("FileDescription", "OctoRender - render farm manager for Blender"),
        StringStruct("FileVersion", "0.9.11"),
        StringStruct("ProductVersion", "0.9.11-beta"),
        StringStruct("LegalCopyright", "Free software, provided as is"),
        StringStruct("OriginalFilename", "OctoRender.exe")])]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])]),
  ],
)
