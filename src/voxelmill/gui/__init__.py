"""Qt/VTK editor for single-part resin preparation.

``MainWindow`` and ``run`` load lazily so a process-job child, which imports
``voxelmill.gui.procjobs`` for its target, does not pull in Qt and VTK.
"""

__all__ = ['MainWindow', 'run']


def __getattr__(name):
    if name in __all__:
        from . import window
        return getattr(window, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
