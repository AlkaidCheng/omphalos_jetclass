"""The tools that the tasks of a job use, one package per tool.

Each package knows only its own tool. Its ``__init__`` may export classes of
its own modules, such as :class:`omphjc.tools.pythia.ShowerStatistics`, and
imports nothing else. Import any other name from the module that defines it.

No module of a tool imports the jobs or the task classes
(:mod:`omphjc.jobs`, :mod:`omphjc.tasks`); the task classes import the
tools.
"""
