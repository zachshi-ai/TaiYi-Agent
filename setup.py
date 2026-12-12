"""Also ship the checked-in Vite build, without copying it into src/."""
from pathlib import Path

from setuptools import find_packages, setup

if not Path("web/dist/index.html").is_file():
    raise RuntimeError("Missing web UI. Run npm ci && npm run build in web/ before packaging.")

setup(
    packages=[*find_packages("src"), "taiyi._web"],
    package_dir={"": "src", "taiyi._web": "web/dist"},
)
