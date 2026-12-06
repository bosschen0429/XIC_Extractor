"""Build the offline guide and the optional CPU kernels into the same wheel."""

from pathlib import Path
from runpy import run_path

from setuptools import setup
from setuptools_rust import Binding, RustExtension

root = Path(__file__).resolve().parent
setup(
    cmdclass={
        "build_py": run_path(str(root / "tools/build_user_guides.py"))["BuildPy"]
    },
    rust_extensions=[
        RustExtension(
            "xic_extractor._measurement_kernels",
            path="xic_extractor/_kernels/Cargo.toml",
            binding=Binding.NoBinding,
            debug=False,
            optional=True,
        )
    ],
)
