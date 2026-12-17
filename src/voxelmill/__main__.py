"""python -m voxelmill entry, and the entry script of the frozen builds.

``--geomworker JOB_DIR`` is the isolated boolean worker (``geomworker``); it is
dispatched before the CLI is imported so the child starts with only NumPy and
manifold3d loaded.
"""
import multiprocessing
import sys

if __name__ == '__main__':
    # A frozen Windows/macOS build re-executes itself for multiprocessing
    # children; this returns at once in every other case.
    multiprocessing.freeze_support()
    if len(sys.argv) > 1 and sys.argv[1] == '--geomworker':
        from voxelmill.geomworker import main as worker_main
        raise SystemExit(worker_main(sys.argv[2:]))
    from voxelmill.cli import main
    raise SystemExit(main())
