#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Random sequences of API calls, to find crashes, deadlocks and leaks.

Every step is logged before it runs, so the output of a crash names the sequence; the same seed replays it.

    python -m tests.chaos --seed 7 --steps 500
    python -m tests.chaos --seed 7 --steps 500 --transforms
    python -m tests.chaos --seed 7 --steps 500 --workers 4
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import logging
import sys

from tests.chaos.sequence import Chaos, log
from tests.helpers import root_checks
from tests.helpers.native_objects import settled_alive
from tests.helpers.process import register_stack_dump


def _run_workers(args: argparse.Namespace) -> None:
    chaos = Chaos(args.seed, transforms=args.transforms, wait_when_stuck=args.wait_when_stuck, workers=args.workers)
    if args.workers == 1:
        asyncio.run(chaos.run(args.steps))
        return

    def work(worker: int, count: int) -> None:
        asyncio.run(chaos.run(count, worker))

    workers: int = args.workers
    share, extra = divmod(int(args.steps), workers)
    counts = [share + 1 if worker < extra else share for worker in range(workers)]
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        runs = [pool.submit(work, worker, count) for worker, count in enumerate(counts)]
        for run in runs:
            run.result()


def _all_released(alive: dict[str, int], factories: int) -> bool:
    return factories == 0 and not any(alive.values())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--steps', type=int, default=300)
    parser.add_argument('--transforms', action='store_true', help='the steps of transforms only, and media for them')
    parser.add_argument(
        '--workers', type=int, default=1, help='threads with an event loop each, running steps over the same objects'
    )
    parser.add_argument(
        '--wait-when-stuck',
        action='store_true',
        help='on a deadlock, wait to be inspected (make hunt) instead of exiting',
    )
    args = parser.parse_args()

    register_stack_dump()
    root_checks.install()
    logging.basicConfig(stream=sys.stdout, format='%(message)s', level=logging.INFO)
    log.info('seed %d, %d steps', args.seed, args.steps)
    if args.workers > 1:
        log.info('%d workers', args.workers)
    _run_workers(args)

    alive, factories = settled_alive(_all_released)
    alive = {name: count for name, count in alive.items() if count != 0}
    log.info('done, %d factories alive, native objects alive: %s', factories, alive)
    leaked = factories != 0 or len(alive) > 0
    if leaked:
        sys.exit(1)
    if len(root_checks.mismatches) > 0:
        log.info('the roots checks failed:\n%s', '\n'.join(root_checks.mismatches))
        sys.exit(1)


if __name__ == '__main__':
    main()
