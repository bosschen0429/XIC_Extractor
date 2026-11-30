from xic_extractor.thermo_reader_install import default_thermo_reader_dir

TARGETED_STRATEGY = "cid-nl"

CANONICAL_SETTINGS_DEFAULTS: dict[str, str] = {
    "data_dir": "C:/your/data/folder",
    "dll_dir": default_thermo_reader_dir().as_posix(),
    "injection_order_source": "",
}
