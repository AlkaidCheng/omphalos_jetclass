"""The software used by tasks, with one package per tool.

Each tool owns its configuration schema and file formats. The catalogue
imports configuration schemas, so package initializers must keep readers
and writers out of the import path. Import them from their defining modules.

Tasks coordinate tools. A tool never imports the catalogue, a different
tool, a project, a job, a task or a command.
"""
