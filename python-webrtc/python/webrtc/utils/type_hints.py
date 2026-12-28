#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Makes the annotations of the package work at run time."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType


def define_in_submodules(package: ModuleType) -> None:
    """Defines the name of a package in its loaded modules, where only type checkers import it.

    Their annotations name the public classes with it, and :func:`typing.get_type_hints` looks names up in the module.
    """
    prefix = f'{package.__name__}.'
    for name, module in list(sys.modules.items()):
        if name.startswith(prefix):
            vars(module).setdefault(package.__name__, package)
