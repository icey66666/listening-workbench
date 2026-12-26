"""Private deployment settings. Default access stays within the chosen runtime."""

import os
from pathlib import Path


def roots_for(runtime):
    roots = [Path(runtime).resolve()]
    for part in os.environ.get("WORKBENCH_AUDIO_ROOTS", "").split(os.pathsep):
        if part:
            root = Path(part)
            if not root.is_absolute() or root.resolve() == Path("/"):
                raise ValueError("WORKBENCH_AUDIO_ROOTS requires explicit absolute directories")
            roots.append(root.resolve())
    return roots
