# Changelog

## Unreleased

### Added

- Process catalogue of the ten JetClass classes (`omphjc processes`), with a
  value-by-value comparison against the official JetClass cards
  (`omphjc check-cards`).
- Delphes cards are read and compared by their evaluated settings
  (`omphjc delphes show`, `omphjc delphes compare`).
- The configuration is a top-level `config/` directory that
  `omphjc config export DIR` copies for editing and `--catalogue PATH` (or
  `OMPHJC_CATALOGUE`) selects.
- `omphjc pythia show` prints the Pythia command file `DelphesPythia8` reads,
  including the MLM matching block for matched processes. (#2)
- `Banner.read` returns the version, event count, cross section and run card
  recorded in a MadGraph event or banner file. (#2)
- A job's seed, shared by MadGraph, Pythia and Delphes, is its process's offset
  plus its job number (`omphjc.jobs.job_seed`). (#2)
- A process is one catalogue entry needing only `label`, `description`, `model`
  and `processes`; `check-cards` lists entries without `reference_cards` as not
  checked. (#3)
- `config/` keeps the files a run reads (`models/`, `madspin/`, `delphes/`)
  apart from the official JetClass cards in `references/`, and the catalogue
  names the Delphes card in `common.delphes_card`. (#3)
- Pythia settings shared by every process live in the catalogue's
  `common.pythia` and `common.pythia_matching` blocks and can be overridden per
  process (`pythia:`) or per run (`omphjc pythia show --set KEY=VALUE`). (#3)
- The five-flavour `p` and `j` definitions written for every process live in
  the catalogue's `common.definitions`. (#3)
- `docs/guide.md` introduces MadGraph, Pythia and Delphes to newcomers: what
  each program does and the syntax of the files it reads. (#4)
- The CMS card distributed with Delphes, from which the JetClass card is
  adapted, is included in `config/references/delphes/` for
  `omphjc delphes compare --reference`. (#5)
- `config/checksums.json` records the SHA-256 hash of every file the
  configuration takes from the JetClass production, MadGraph and Delphes. (#6)
- A catalogue entry whose process or model name is not a plain name (letters,
  digits, `_`, `.` and `-`) is rejected when the catalogue loads. (#8)
- `omphjc.madgraph.generate_events` runs MadGraph for one process in a working
  directory of its own and returns the event file with its banner. (#9)
- `omphjc generate` runs the MadGraph stage of one job in
  `<outdir>/<process>/job_<N>/` and records the run in its `manifest.json`. (#10)
- `omphjc shower` runs Pythia 8 on a job's generated events through
  `DelphesPythia8` and keeps the generator record of every showered event. (#12)
- Each stage records its wall time, CPU time and peak memory in the job's
  `manifest.json`. (#13)
- `omphjc clean --set-aside` deletes the folders a rerun set aside, which the
  stage reports now count. (#14)
- `omphjc simulate` runs Delphes on a job's showered events through
  `DelphesROOT`, with the process's detector card or one given by `--card`. (#15)
- `omphjc generate` records the cores MadGraph ran on as `n_cores` in the
  stage's metadata. (#30)
- `omphjc.events.readers.reader_for` returns the `EventReader` of an event file,
  whose `read_particles`, `iterate_particles` and `count_events` read the
  generator record of a Delphes ROOT file, such as the shower's
  `particles.root`, as one awkward record per event with `part_t` in mm. (#39)
- `omphjc.events.stable_particles.StableParticleDefinition` marks as final the
  long-lived particles the shower decayed, and their decay products as not
  final, as Parnassus expects. (#39)
- `omphjc.tools.parnassus.hepmc_input.write_hepmc_input` writes the final state
  of a particle record as the HepMC3 file Parnassus reads, on as many threads as
  `threads` asks. (#41)
- `environment/check_requirements.py` checks that an installed environment
  meets every requirement that omphjc, Parnassus and the packages they reach
  declare. (#43)
- `environment/environment.yml` describes a conda environment for omphjc, and
  `environment/Dockerfile` builds an image of it with MadGraph 3.8.1, which
  each release publishes as `ghcr.io/alkaidcheng/omphjc:<version>`. (#44, #46)
- `omphjc.tools.madgraph.lhe_file.LHEFile.fingerprint` returns a fingerprint of
  an LHE file, the same for two files with the same events and cards. (#50,
  #51)
- `omphjc.data_files.DataFile` is the base class of the classes that hold the
  content of one file format each, the first three being `ProcCard`,
  `SLHACard` and `LHEFile` for MadGraph's process card, parameter card and
  event file. (#51)
- `Card.differences` lists the differences between two cards of one class,
  built with the `Difference.between_mappings` and
  `Difference.between_collections` constructors. (#53)
- `omphjc.events.delphes_root.DelphesROOTFile.fingerprint` returns a
  fingerprint of a Delphes ROOT file from the structure of its tree and a
  sample of its entries, the same for two files with the same events. (#55)
- A job directory holds `job.json` with the job's process, number and seed
  (`omphjc.jobs.JobIdentity`), and no stage runs in the directory of another
  job. (#61)
- `omphjc.file_content` reads the files that no tool's class reads as
  `JSONFile`, `YAMLFile`, `TextFile` or `BinaryFile`, each with a fingerprint.
  (#111)
- `omphjc.processes.CatalogueFile` reads a catalogue as a file format, whose
  fingerprint covers its value with the paths as written, so comments, layout
  and the directory of the file leave it unchanged. (#112)
- `omphjc.tools.madgraph.ufo_model.UFOModel` reads a UFO model
  directory as a file format, whose fingerprint leaves out the caches that an
  import of the model writes. (#121)
- `omphjc.schema.Schema` is the base class of a frozen dataclass that reads
  itself from a mapping (`from_dict`) and, unless a subclass sets
  `check_types=False`, checks every field against its type annotation. (#125)
- The `common` block of a catalogue can give every key of a process that has
  a default, such as `madspin_card`, `matching` or `seed_offset`, and a
  process can give its own `delphes_card`, `models_dir` and
  `pythia_matching`. (#127)
- `omphjc init [PROJECT_DIR] --catalogue NAME|PATH` makes a directory a
  project, with a read-only copy of the catalogue, `catalogue.yaml`, that every
  job in it runs. (#115)
- `Job.from_dir` and `Task.read` make a job from its directory and a task from
  the file of its record, with the process that the catalogue of their project
  defines. (#118)
- `project.json` records the kind of its project, and a project of another
  kind, or made by an earlier version of omphjc, is refused. (#119)
- `omphjc project init` adds each project to a registry in `~/.omphjc` (or
  `OMPHJC_HOME`), which `omphjc project list`, `register` and `unregister` show
  and change. (#122)
- `omphjc project switch NAME` makes a registered project the active project,
  as `omphjc project init` does for the project that it makes, and
  `omphjc project current` prints it. (#126)
- A process of a catalogue can set `enable_madspin: false`, which generates it
  without MadSpin even when it has a MadSpin card. (#130)
- A field of a `Schema` can hold a class: `type[X]` takes `X` or a subclass
  of it. (#136)
- `Project.containing(path)` opens the project that holds a path, found in the
  directories above it as git finds a repository. (#133)
- A task class can state the steps of its run (`Task.artifacts`,
  `Task.validate`, `Task.execute`), and `Task.run` then clears, stamps and
  seals its directory. (#134)
- `project.json` records the fingerprint of every file that `omphjc project init`
  copies into `config/`, and a job refuses a project in which one of them was
  edited or removed. (#149)
- `omphjc project init --symlink` links the files that a catalogue names into
  `config/` in place of copying them, and `omphjc project realize` replaces the
  links by read-only copies. (#150)
- `FileContent.validate` checks the content of a file against its format when a
  task asks, and `DelphesROOTFile.validate` checks the branches of the particle
  record without reading an event. (#153)
- `Task.cached_outputs()` gives the outputs of a done task as its record holds
  them, each with its format. (#159)
- The job commands and `omphjc project realize` take `--project NAME` (or
  `OMPHJC_PROJECT`), find their project from any directory inside it, and use
  the active project only when typed at a terminal. (#164)
- `omphjc generate` and `omphjc simulate` copy a file that the stage reads from
  outside the project, such as a card given with `--card`, into the stage's
  directory, or link it there with `--link-inputs`. (#167)
- A task class is found through the entry points of the group `omphjc.tasks`,
  so an installed package can add task classes and `Task.read` needs no import
  of `omphjc.tasks` first. (#174)
- `Task.files` holds the inputs and the outputs of a task in a `TaskIO`,
  which places the inputs of a run and checks and fingerprints its outputs.
  (#180)
- The declaration of each input of a task finds its file and tells what its
  source holds now (`TaskInput.find_file`, `TaskInput.current_fingerprint`),
  so a package can add a kind of input, and `Task.validate_current_inputs`
  checks a kept result against them. (#181)
- `Job.has_task` tells whether a job holds the record of a task of a name. (#182)
- `Job.task_names` lists the tasks of a class of task from the identities in
  their records, without making the tasks. (#183)
- `Stamp.as_record` and `Stamp.from_record` write and read the record of a
  stamp, and `clear_artifacts` stamps a directory that holds neither a stamp
  nor an artifact when given `stamp_if_missing`. (#189)
- `RecordFile.as_record` writes the fields of a record by name unless its
  class writes them itself, and an error class states the remedy that its
  messages end with in `RecordFileError.default_remedy`. (#196)
- `YAMLFile.from_bytes` and `BinaryFile.from_bytes` read the content of a file
  from bytes already read, and `copy_read_only` copies such bytes
  (`source_bytes`), so that `project init` fingerprints the files of a project
  from the bytes it copies. (#197)
- `omphjc doctor` reports what is wrong with a project, starting with its
  registry entry and the files of its `config/`, and exits with status 1 when
  it finds a problem. (#205)
- `omphjc doctor` reports a catalogue that this version of omphjc cannot read,
  and the version of omphjc that made the project. (#207)
- `omphjc doctor` checks each path that the catalogue names: where it leads,
  whether it exists and whether it is inside the project. (#208)
- `omphjc.schema.convert` reads a `list[X]`, so that a task whose setting is a
  list, such as a list of paths, can be read back from its `task.json`. (#210)
- `omphjc doctor` checks that each path in the settings of a task exists. (#210)
- `omphjc.filetree.is_executable_file` tells whether a path leads to a regular
  file that this process may run. (#212)
- `omphjc.version.Version` reads, prints and compares the version of a piece
  of software as PEP 440 writes it. (#213)
- `Program.versions` reads the versions of the software that a program runs
  from its installation as `Version`s, MadGraph's from its `madgraph/VERSION`
  file. (#214)
- `omphjc doctor` looks for each program that the tasks run, on PATH and at
  each path that the tasks were given, and shows the version of MadGraph.
  (#215)
- `omphjc.conda_environment.CondaEnvironment` finds the conda environment that
  installed a program and reads the records of its packages. (#216)
- `omphjc.programs.VersionSource` reads the versions that an installation
  states, in place of overriding `Program.read_versions`, and a program names
  its sources in `Program.version_sources`. (#217)
- `omphjc.conda_environment.CondaVersionSource` reads the versions of a
  program's software from the conda environment that installed it, so
  `omphjc doctor` shows those of Delphes and Pythia 8. (#218)
- `omphjc.file_access.PathStatus` says what keeps a path from being used as a
  file, a directory or a program. (#220)
- `omphjc.exceptions.FileReadError` is the base class of the errors of a read
  of a file: `MissingFileError`, `UnreadableFileError` and `InvalidFileError`.
  (#222)
- `omphjc.file_access.open_regular_file(follow_symlinks=False)` refuses a
  symbolic link at the path that it opens, which
  `PathStatus.observe(follow_symlinks=False)` looks at itself. (#230)
- `omphjc.file_access.read_regular_file`, `omphjc.file_access.read_text` and
  `omphjc.formats.JSONFile.read` take `follow_symlinks`, as `open_regular_file`
  does. (#231)
- `FileContent.path_kind` states whether a format reads a file or a
  directory, and `PathInput.path_problem` checks a path against it. (#239)
- `omphjc.file_access.PathStatus.read_error` gives the error of a read of a
  path that failed, by what is at the path. (#246)
- `omphjc.file_access.validate_path` returns a path that leads to a file, a
  directory or an entry of any kind and raises a `MissingFileError` or an
  `UnreadableFileError` for any other, and `reading` raises the same errors
  for a call on a path that fails. (#250)
- `omphjc.programs.read_log` returns the text of a log file. (#250)
- `omphjc.programs.command_line` writes arguments as one command for the
  shell of the user's system. (#256)
- `Job.records` gives the records of the tasks of a job, each read from disk
  once (`JobRecords`). (#252)
- `omphjc.integer_ranges.IntegerRanges` holds a set of integers as ranges and
  reads one from text such as `1-500,640`. (#254)
- `omphjc job specify NAME --jobs JOBS` specifies jobs of a process in a
  project, as `MCProduction.specify_jobs` does. (#257)
- `omphjc doctor` lists the jobs that have a directory and are not specified.
  (#257)
- `--tag TAG` on `omphjc generate madgraph`, `omphjc shower pythia` and
  `omphjc simulate delphes` runs a task of its own beside the task without a
  tag. (#260)
- `--upstream [INPUT=]TASK` on the same commands names the task of the job
  that a task reads, and the report of a command shows it in a row such as
  `events from`. (#261)
- `Job.task_statuses()` gives the status of each task of a job with its
  reason, judged from the records of the job without making a task. (#264)
- `omphjc status [NAME]` lists the tasks of the specified jobs that need
  attention, and exits with status 1 unless every task is done or accepted
  and every specified job has started. (#265)
- `omphjc.file_lock.FileLock` holds an exclusive lock of the operating system
  on a file, which the system releases when the process holding it ends. (#267)
- `omphjc.filetree.make_missing_dirs` makes the missing directories of a path,
  and `remove_empty_dirs` removes them again while they are empty. (#268)
- `omphjc.heartbeat.Heartbeat` touches a file at a fixed interval while a block
  of code runs, so that the modification time of the file tells whether the
  process running it is alive. (#270)
- `omphjc.file_access.validated_stat` checks a path as `validate_path` does
  and returns the status of the entry that it looked at. (#270)
- `omphjc status` reports a running task as `lost` when its run has not
  touched its heartbeat file, `logs/<run_id>.heartbeat`, for two hours
  (`--lost-after`), and `task.json` records the heartbeat interval of each run
  (schema 12, a record written before is refused). (#271)
- Mapping fields can opt into recursive updates with `merge=True` and accept
  `Replace` for a whole mapping or any one of its nested mappings. (#278)
- Schema fields marked `flatten=True` accept flat or nested keys, and
  `from_dict()` and `to_dict()` can select either layout for those fields. (#282)
- Schema fields accept `Choice`, `Minimum`, `Maximum` and `Range` as validators.
  For example, `validators=[Range(0, 1)]` accepts a value between zero and
  one, including both endpoints, after conversion. (#296)
- The validator `CaseInsensitiveKeys` makes a mapping field refuse two names that
  differ only in case, in place of the `case_insensitive_keys` option of `field`.
  (#301)
- `Task.input_sources` gives the upstream task that each input is read from,
  with its record, once `Task.prepare()` has run. (#304)
- A task class derives entries of its parameters from its inputs with
  `Task.derive_parameters`. (#305)
- `omphjc.schema.NestedMapping` is a read-only mapping whose `|` merges nested
  mappings by key, to the depth `max_depth`. (#307)
- A field declared with `merge=True` holds its value as
  `omphjc.schema.MergedMapping`, whose `given` and `derived` are the two parts
  of its entries. (#308)
- `omphjc project init` warns about settings of the catalogue that a task
  refuses, and `omphjc doctor` lists them, by the rules that a task class
  states in `MCProductionTask.validate_process`. (#310)
- `RunCard.differences_from_request` compares a run card that MadGraph wrote
  with the settings that it was given, and `ProcCard.processes` gives the
  processes of a card. (#313)
- A class of task can refuse a run whose programs did not do what it asked, in
  `Task.validate_execution`. (#314)
- A generation fails when the event file states other processes or run-card
  values than it asked for, such as a setting that MadGraph ignored. (#314)

### Changed

- A stage command refuses an upstream task whose own input changed after it
  ran, such as a shower of events that were generated again, and names the
  command to run first. (#163)
- `UFOModel` leaves hidden files, such as `.DS_Store`, out of the fingerprint of
  a model, and `omphjc generate` does not copy them. (#149)
- `omphjc project init` leaves hidden files, and the caches that MadGraph writes
  into a model folder, out of the directories that it copies. (#149)
- `Task.execute` is renamed `Task.run_protocol`, and `Task.execute` now holds
  only the work of a run, which `run_protocol` calls between clearing and
  sealing the directory. (#134)
- `Task.inputs` is a mapping by name, in which
  `UpstreamInput(task=ShowerTask, output="events")` names the upstream class and
  the output it reads, and a task works out what it makes in the property
  `Task.outputs`, each output a `TaskOutput` with the class of its format and its
  path. (#139)
- The detector card of `omphjc simulate` is an input of the simulation, a
  `PathInput` compared by the fingerprint of its settings, in place of a
  parameter; such an input is recorded in `task.json` by its fingerprint alone,
  and a `task.json` written before is refused. (#140)
- The cards that a task writes for its program are outputs of the task, checked
  as any output is, in place of `RunResult.cards`; the MadGraph cards are those
  of MadGraph's `Cards` directory rather than copies, and a `task.json` written
  before is refused. (#141)
- `MadGraphGeneration` writes the MadGraph scripts, copies the model and runs
  `mg5_aMC` itself, in place of `omphjc.tools.madgraph.driver`, which is
  removed. (#145)
- `DelphesSimulation` writes its detector card and runs `DelphesROOT` itself, in
  place of `omphjc.tools.delphes.driver`, which is removed; a task names the
  program it starts in `Task.program`, one of the programs that
  `omphjc.programs` lists with the software that provides each, and one that
  cannot be found is refused with a `ProgramNotFoundError` that says how to
  install that software or give the path of the program. (#142)
- `PythiaShower` writes its command file and Delphes card and runs
  `DelphesPythia8` itself, in place of `omphjc.tools.pythia.driver`, which is
  removed; Pythia's statistics are read with `ShowerStatistics.from_log`. (#143)
- `PythiaShower` deletes its uncompressed copy of the generated events when
  `DelphesPythia8` ends, so a shower no longer keeps a second copy of its
  input. (#144)
- `MadGraphGeneration` reads the model folder and the MadSpin card as inputs
  recorded by their fingerprints, so a changed model or card refuses a finished
  generation unless `omphjc generate --accept-input` keeps it or `--force`
  replaces it. (#146)
- Every argument and attribute of the drivers, run records, stages and CLI that
  holds a file path ends in `_path` and every one that holds a directory in
  `_dir`. (#16)
- Python names follow one verb per idea and say what they return, for example
  `read_card`, `parse_statistics`, `format_duration`, `uses_madspin`,
  `is_occupied` and `make_error`; `madgraph.verify` is `madgraph.reference` and
  `madgraph.runcard` is `madgraph.run_card`. (#17)
- The first stage's directory and manifest record are named `generate` after
  its command, the job number is `--job-id` on the command line and `job_id` in
  the manifest, and the peak memory is `peak_memory_mib`. (#18)
- `compare_process` and `compare_all` report `omphjc.comparison.Difference`
  records like the Pythia and Delphes comparisons, `compare_all` keyed by
  process name; `Mismatch` is gone. (#19)
- Run records derive from `omphjc.workspace.Run` and `ProgramRun`, which carry
  the fields every run shares, and MadGraph's event file is `output_path` like
  the other runs' outputs. (#21)
- A workspace's `sealed_run` context manager readies the directory on entry and
  seals the run's artifacts on exit, in place of `prepare` and
  `seal_artifacts`. (#22)
- `omphjc.workspace.Workspace` is the stamped directory alone, whose subclass
  names its purpose and artifacts, and `ProgramWorkspace` adds the external
  program, which `MadGraphWorkspace`, `ShowerWorkspace` and
  `SimulationWorkspace` now name in class attributes. (#23)
- `StageOutcome` lives in `omphjc.jobs.manifest` beside `StageRecord`, whose
  `running`, `failed` and `done` constructors build the record of each state.
  (#24)
- `omphjc.jobs.Job.require_done` returns the record of a finished stage or
  says which command to run first. (#24)
- Installing omphjc also installs numpy, awkward and uproot. (#39)
- Installing omphjc from source compiles its C++ extension, which needs a C++17
  standard library that formats floating-point numbers. (#41)
- Reading a Delphes card in a Python without `tkinter` says that Tcl support is
  needed and points to the README. (#42)
- `omphjc.jobs` names its types after tasks: `TaskRecord`, `TaskOutcome`,
  `Job.run_task` and `Job.task_dir` replace `StageRecord`, `StageOutcome`,
  `Job.run_stage` and `Job.stage_dir`. (#48)
- A stage's record in `manifest.json` holds what the stage made under
  `result`: its outputs by name, an event file with its format and event
  count, and its metadata (`omphjc.jobs.TaskResult`). (#49)
- `omphjc check-cards` and `omphjc delphes compare` report an item that only
  one side holds as `missing <item>: <value>` or `unexpected <item>: <value>`,
  and `Difference` holds `None` as the value of the side that lacks it. (#53)
- `Banner` holds its cards as `RunCard`, `ProcCard`, `SLHACard` and
  `MadSpinCard` objects, whose `from_text` and `differences` methods replace
  the `parse_*` and `compare_*` functions of the MadGraph cards. (#54)
- `omphjc check-cards` names each difference by its card, as in
  `madspin_card.decay`, and reports a MadSpin card that only one side has as
  a missing or an unexpected card. (#54)
- A `DataFile` class states `format_name` and `record_version` in place of
  `record_scheme`, and a fingerprint starts with both, as in `run_card-v1:`.
  (#54)
- `compare_process` and `compare_all` are in `omphjc.validation.cards`,
  which replaces `omphjc.tools.madgraph.reference`. (#54)
- `omphjc simulate` records the number of events counted in `delphes.root`
  in place of the shower's count. (#56)
- `omphjc shower` and `omphjc simulate` compare the fingerprint of the events
  they read, recorded in `manifest.json` with each stage's event file, in
  place of the cards and settings of the stage before. (#57)
- `PythiaCmnd` and `DelphesCard` hold the Pythia command file and the
  Delphes card, and their methods replace the functions of
  `omphjc.tools.pythia.cmnd` and `omphjc.tools.delphes.card` that parsed,
  wrote and compared them. (#58)
- `omphjc generate`, `omphjc shower` and `omphjc simulate` refuse a stage
  with an output that no longer has the size recorded in `manifest.json`,
  until the stage is run again with `--force`. (#59)
- The record of a task and the types of its result live in
  `omphjc.jobs.records`. (#60)
- `Job.check_stage`, `StageCheck` and `StageStatus` are renamed `Job.task`,
  `Task` and `TaskStatus`, in `omphjc.jobs.task`, the former
  `omphjc.jobs.records`. (#64)
- Each stage keeps its record in `<stage>/task.json`, read through
  `Job.task_record`, and `manifest.json` is an index of the stages;
  `Job.manifest` is removed and a job of an earlier version is run again
  from `omphjc generate --force`. (#65)
- `omphjc generate`, `omphjc shower` and `omphjc simulate` refuse a task that
  ran with other parameters by naming each parameter that differs, a nested
  one by its dotted path, with the value it ran with and the current one.
  (#66)
- `task.json` keeps every run of a task, with its status, times, log and
  usage, and the reports of `omphjc generate`, `omphjc shower` and
  `omphjc simulate` count the runs of a task run more than once. (#67)
- Each run of a task writes its log in `<stage>/runs/<run_id>/`, named by
  the run ID that `task.json` records and the stage reports print first, and
  later runs leave it in place. (#68)
- `omphjc shower` and `omphjc simulate` take `--accept-input`, which keeps a
  result whose input events changed and records the acceptance in
  `task.json`. (#70)
- `task.json` lists the cards each stage ran with under `result.cards`,
  each with its path and SHA-256, in place of the `cards`, `settings` and
  `card` entries of the metadata. (#72)
- A card class names its card, its file and what the card is (`card_name`,
  `file_name`, `description`). (#73)
- A workspace lists the classes of its cards in `card_classes`, and a
  driver's run record names the cards of its run in `card_paths`, in place
  of `ShowerRun.cmnd_path`, `ShowerRun.card_path` and
  `SimulationRun.card_path`. (#74)
- `Job` addresses a task by its `Stage` (`GenerateStage`, `ShowerStage`,
  `SimulateStage`) in place of the name of the task. (#75)
- `omphjc.jobs.simulate` takes a detector simulator, such as
  `omphjc.tools.delphes.adapter.DelphesSimulator`. (#76)
- Every tool raises `omphjc.programs.ProgramError`; `MadGraphError`,
  `ShowerError` and `SimulationError` are removed. (#78)
- A task's outputs are recorded by their format class
  (`DataFile.record_file`) as an `omphjc.data_files.FileRecord`, or an
  `omphjc.events.EventFileRecord` for an event file, in place of
  `TaskOutput` and `EventOutput` of `omphjc.jobs`. (#79)
- A task's cards are recorded by their card classes (`record_cards`) with
  the fingerprint of their parsed content, in place of `TaskCard` and the
  SHA-256 of the file. (#80)
- A driver's run record carries the record of each card
  (`omphjc.workspace.Run.cards`), made by `Workspace.card_records`, in place
  of `Run.card_paths`, `Workspace.card_paths` and `record_cards`. (#81)
- `FileRecord.from_record` and `EventFileRecord.from_record` read a file
  record back from `task.json` by the fields of its class. (#82)
- The result of a task is an `omphjc.runs.RunResult`, with `EVENTS_OUTPUT`,
  in place of `TaskResult` of `omphjc.jobs`. (#83)
- `omphjc.jobs.job_file.JobFile` is the base class of `job.json`,
  `manifest.json` and `task.json`, in place of
  `omphjc.jobs.record_file.RecordFile`. (#84)
- `omphjc.events.EventSource` names an event file and its format for the
  readers and simulators, in place of `EventFile`. (#85)
- `omphjc.programs.ProgramSession` runs the programs of one run under one
  log and one time limit. (#87)
- The log of every run is `run.log`, in place of `madgraph.log`,
  `shower.log` and `simulate.log`. (#88)
- `omphjc.workspace.Workspace` is the directory of one run: its `sealed_run`
  takes the run's purpose and artifacts and starts its time limit, and its
  programs are `Workspace.programs`. (#89)
- `Stage` and the class of each stage are in `omphjc.stages`, in place of
  `omphjc.jobs`. (#90)
- The log of each run of a stage is `logs/<run_id>.log` in the stage's
  directory, in place of `runs/<run_id>/run.log`, and a run in `task.json`
  has no `log`. (#91)
- A task has an identity, `omphjc.jobs.TaskIdentity` (its stage, its tool and
  a tag), which `task.json` records and by which `Job` addresses it, in
  place of its stage. (#92)
- The directory of a task is named after its identity: `generate-madgraph`,
  `shower-pythia` and `simulate-delphes`, in place of `generate`, `shower`
  and `simulate`. (#92)
- `omphjc.jobs.Task` belongs to its job and gives its record, its status and
  its events, in place of `Job.task_record`, `Job.task_record_path`,
  `Job.require_done` and `Task.read`. (#94)
- A task is an object of its class in `omphjc.tasks` (`MadGraphGeneration`,
  `PythiaShower`, `DelphesSimulation`), which states what it reads, gives
  its parameters and makes its files. (#95)
- `task.json` records the `settings` its task was made with, from which
  `Job.tasks` makes each task again as an object of its class. (#95)
- `omphjc.jobs.Task.run` runs a task and records it, in place of
  `Job.run_task`. (#96)
- The parameters in `task.json` name the event count `n_events`, in place of
  `events`, and the Pythia overrides of a shower `overrides`, in place of
  `pythia`. (#97)
- `task.json` records each input of its task under `inputs`, with the task
  that made its events and their fingerprint, apart from its `parameters`. (#98)
- `omphjc.jobs.TaskInput` names the class of the task that makes an input, such
  as the family `omphjc.tasks.ShowerTask`, and the output of that class it
  reads (`TaskOutput`, with the format of its file), in place of its stage, and
  a task is bound when it is made to the only task of that class in its job
  unless its `upstream` names one. (#99)
- `omphjc.jobs.Job.get_task` returns a task of the job from its name or its
  record, in place of `Job.task_from_record`. (#99)
- `omphjc.jobs.Task.input_files` gives a task the files it reads, in any
  format, in place of `Task.input_events`, and `parameters` and `execute` take
  them. (#99)
- A job file that cannot be read raises `omphjc.jobs.JobFileError`; for a
  `task.json` it is a `TaskRecordError`, which adds the likely cause and the ways
  to go on. (#100)
- The refusal of a done task whose inputs changed names `--accept-input` when
  that option would keep the task's result. (#101)
- The commands make the task classes and run them, and the stage functions
  `generate`, `shower` and `simulate` of `omphjc.jobs` and
  `omphjc.tools.delphes.adapter.DelphesSimulator` are removed. (#102)
- `omphjc.jobs.RunStatus` names how a run ended, in place of the string
  constants `omphjc.jobs.DONE`, `FAILED`, `INTERRUPTED` and `RUNNING`. (#104)
- `omphjc.processes.input_card.InputCard.differences_from_official` returns
  the differences of a card from its official card, in place of
  `checked_differences`. (#106)
- The `input` row that a stage report prints for an accepted input names each
  fingerprint it shows, as `ran on fingerprint "lhe-v1:3f2a9c1e..."`. (#107)
- `omphjc.data_files` becomes `omphjc.file_content`, with `DataFile` renamed
  `FileContent` and `omphjc.events.EventDataFile` renamed `EventFileContent`.
  (#108)
- `omphjc.jobs.JobFileError` becomes `RecordFileError`, and `JobFile`, the base
  class of the JSON files of a job, becomes
  `omphjc.jobs.record_file.RecordFile`. (#109)
- `omphjc.file_content` becomes the package `omphjc.formats`, which exports
  `FileContent`, `FileRecord` and `Card`, each defined in a module of its own.
  (#110)
- `FileRecord.fingerprint` is always set, and `TaskRecord.read` refuses a
  `task.json` that records a file without a fingerprint. (#111)
- A path that the catalogue names is checked when it is used, not when the
  catalogue is read, and `ProcessSpec` holds it as an
  `omphjc.processes.PathSetting`. (#113)
- `omphjc generate`, `shower`, `simulate` and `clean` run the catalogue of the
  project that `--project-dir` names, the current directory by default, in
  place of `--outdir` and `--catalogue`. (#115)
- `--catalogue` is an option of `init`, `processes`, `check-cards` and
  `pythia show`, not of `omphjc`, and takes the name of an included catalogue
  or the path of a file. (#115)
- `Project`, `ProjectRecord`, `RecordFile` and their refusals move from
  `omphjc.jobs` to the package `omphjc.projects`. (#116)
- `omphjc project init` copies the catalogue and every file and directory that
  it names by a relative path into `config/` in the project, and the jobs read
  those copies, so a project no longer depends on the directory that its
  catalogue came from. (#131)
- `Project.init` and `Project.from_dir`, which replaces `Project.read`, take the
  format of the configuration file from the class they are called on, and
  `omphjc.projects.MCProduction` is the project of a process catalogue, with
  its `processes()`. (#117)
- A project is opened by its directory, `MCProduction(root_dir)`, which reads
  its `project.json`, in place of `MCProduction.from_dir`. (#165)
- `Job` takes the name of a process in place of its `ProcessSpec`, and
  `MCProduction.processes` reads the catalogue once for each project object.
  (#166)
- `omphjc.jobs.MAX_JOB_SEED` states the largest seed of a job, in place of the
  limit that the jobs layer read from the Pythia tool. (#123)
- `PathSetting` moves to `omphjc.schema` as `PathField`, with `FilePathField`
  and `DirectoryPathField` in place of its `kind` argument; a path field holds
  only the path as written, and `ProcessSpec.resolved_path` resolves it
  against the new `ProcessSpec.base_dir`. (#125)
- `ProcessSpec` is an `omphjc.schema.Schema`, which checks each field when a
  process is made, takes its fields by keyword, refuses a relative `base_dir`
  and holds the models directory as `models_dir`, with `model_dir` derived
  from it; `SettingsBlock` is gone. (#127)
- `omphjc.processes.RunCardValue` and `SettingValue` are gone: a Pythia value
  is an `omphjc.schema.Scalar`, and a value of a MadGraph card is
  `omphjc.tools.madgraph.run_card.CardValue`. (#129)
- `omphjc project init NAME` takes the place of `omphjc init`: a project has a
  name, which `project.json` records, and its directory is `NAME` in the
  current directory unless `--dir` names another. (#120)
- The parameters of `omphjc shower` in `task.json` no longer hold `n_events`,
  so `--accept-input` keeps a shower whose events were generated again with
  another event count. (#124)
- The stamp of a task directory names its owner, the task that runs in it
  (`simulate-delphes`), under the key `owner`; it held a purpose
  (`delphes-simulation`) under `purpose`. A directory stamped before is
  refused. (#138)
- `omphjc.stages.Stage` is one class, with `GENERATE_STAGE`, `SHOWER_STAGE` and
  `SIMULATE_STAGE` as its values, in place of a subclass for each stage. (#128)
- `DelphesROOTFile` and the modules `omphjc.root_files` and `omphjc.root_io`
  load awkward, numpy and uproot only when a ROOT file is read. (#137)
- A project makes its jobs with `MCProduction.job` and finds those on disk
  with `MCProduction.jobs`, in place of `Job(spec, project_dir, job_id)` and
  `Job.from_dir`. (#133)
- `task.json` names the job of its task by process and job number, and
  `MCProduction.task` returns a task of a job by its name; a record written by
  an earlier version is refused. (#135)
- A `ROOTFile` object keeps the path of its file and hashes the leaves when
  its fingerprint is first asked for, so `ROOTFile.read` no longer reads a
  leaf. (#151)
- A `DelphesROOTFile` object reads the particle record of its file with
  `read_particles` and `iterate_particles`, as a `ParticleEventFile`, in place
  of `reader_for`, `EventReader`, `DelphesRootReader` and `EventSource`, which
  are removed. (#152)
- `EventFormat` is removed, and `task.json` no longer records the format of
  an event file, which its fingerprint names (schema 5; a record written
  before is refused). (#154)
- A task class states what its tasks read in `requires`, the class variable
  that was named `inputs`. (#155)
- A task takes the files it reads from `Task.inputs`, which `Task.prepare()`
  sets before a run, in place of `Task.input_files()` and the files argument
  of its methods. (#156)
- `EventFileRecord` and `Task.events` are removed: `task.json` keeps the
  number of events that a task made in its metadata as `n_events` (schema 6; a
  record written before is refused), and `omphjc shower` reads the count of its
  input from the header of the LHE file. (#157)
- A file that a task reads or records is a `TaskFile`, in place of `FileRecord`
  and `InputFile`. (#159)
- A task class gives its outputs as `TaskFile`s in `Task.produces()`, in place of
  the `outputs` property and `TaskOutput`. (#160)
- `UpstreamInput` names the file that it reads with `name`, a key of what the
  upstream task produces, in place of `output`. (#162)
- `omphjc.safe_paths.require_name` checks a name against a `NameRule`, in place
  of `require_plain_name` and `require_portable_name`, and every refused name is
  reported in one form. (#168)
- The directories of a project, a job and a task are `project_dir`, `job_dir` and
  `task_dir` on each object that holds or uses them, in place of
  `Project.root_dir`, `Job.root_dir`, `Task.directory` and the argument
  `root_dir` of `Project.init`. (#170)
- `Job.get_record` is renamed `Job.get_task_record`. (#171)
- `task.json` names beside each path the directory that it is relative to
  (`Task.root_dirs`), and a task makes the paths full when it reads its record
  (schema 7; a record written before is refused). (#171)
- The methods of `RecordFile` take no `root_dir`. (#171)
- `task.json` records each input as a file, with its task, its root and its
  path, its size and its fingerprint, and keeps the accepted inputs in
  `accepted`, in place of `InputRecord` (schema 8; a record written before is
  refused). (#172)
- A failed or interrupted run records its wall time, what its programs used
  and the folder it set aside, as a done run does, and `Task.run_protocol`
  returns a `RunResult`, in place of `TaskOutcome`. (#173)
- `task.json` names what a run says about its end `message`, in place of
  `error` (schema 9; a record written before is refused). (#173)
- `TaskRecord` and the classes of a record move from `omphjc.jobs.task` to
  `omphjc.jobs.task_record`, and `TaskRegistry` to `omphjc.jobs.task_registry`;
  `omphjc.jobs` exports them as before. (#177)
- `task.json` names the directory that each path is relative to in `base`, in
  place of `root` (schema 10; a record written before is refused). (#178)
- `Task.base_dirs` gives the directories of a task's record as a
  `BaseDirectories`, in place of `Task.root_dirs`, `get_root_dir`,
  `resolved_path` and `rooted_path`. (#178)
- `TaskRecord.ended` records a failed or interrupted run, in place of
  `TaskRecord.failed` and `TaskRecord.interrupted`, and `TaskRecord.rerun`
  takes the settings and the inputs of the new run. (#179)
- `TaskInput`, `UpstreamInput` and `PathInput` move from `omphjc.jobs.task` to
  `omphjc.jobs.task_input`; `omphjc.jobs` exports them as before. (#181)
- `Task.prepare` chooses the upstream task of an input that `upstream` leaves
  out, first the one that the task's own record names, read once for all the
  inputs, and then the only one of the input's class, so a task can be made
  before its upstream task exists and `Task.upstream` keeps only the names
  given. (#183)
- `TerminationError` and `exception_on_termination` move from `omphjc.jobs`
  to `omphjc.programs`. (#198)
- `MG5_AMC`, `DELPHES_PYTHIA8` and `DELPHES_ROOT` move from `omphjc.programs`
  to the `program` module of their tools, such as
  `omphjc.tools.madgraph.program`. (#211)
- `open_regular_file` and `is_executable_file` move from `omphjc.filetree` to
  `omphjc.file_access`, and `UnreadableFileError` to `omphjc.exceptions`.
  (#220)
- A file that omphjc reads and finds to be another kind of entry is named by
  what it is, such as "is a directory" or "is a named pipe", where the refusal
  said "is not a file". (#220)
- `ProcessSpec.resolved_path` names a path of the catalogue by what is at it,
  such as "is a directory" or "cannot be read (Permission denied)", where it
  said "is not a file" or raised a `PermissionError`. (#233)
- A file that a format reads and finds missing raises a `MissingFileError`,
  still a `FileNotFoundError`, that says "<path> does not exist" where Python's
  message gave the error number. (#222)
- `omphjc.exceptions.UnreadableFileError` is an `OSError` instead of a
  `ValueError`. (#232)
- `TextFile.read` and the readers of the cards refuse a file that is not UTF-8
  text with an `InvalidFileError` that names the path and the first byte that
  is not, where they raised Python's `UnicodeDecodeError`. (#223)
- `JSONFile.read` and `YAMLFile.read` refuse a file that does not parse with an
  `InvalidFileError` that says on one line where the parser stopped, such as
  "is not a valid YAML file: mapping values are not allowed here: line 1
  column 5". (#223)
- `read_catalogue` lets an error of its read pass unchanged, such as the
  `InvalidFileError` of a file that is not YAML, where it raised a
  `CatalogueError` that named the path twice. (#223)
- The readers of omphjc's records, such as `project.json` and `task.json`, keep
  their own errors, such as `TaskRecordError`, and give the parser's words,
  such as "is not a valid JSON file: …" or "is not UTF-8 text (…)", where they
  said "is not valid JSON". (#223)
- `--catalogue` names a path that is not a file by what is wrong with it, such
  as "does not exist", "is a directory" or "cannot be read (Permission
  denied)", where it said "is not a file" or raised a `PermissionError`. (#236)
- `YAMLFile.from_text` replaces `YAMLFile.from_bytes` and raises a `ValueError`
  for text that is not YAML, where `from_bytes` raised a `yaml.YAMLError`.
  (#223)
- The readers of the cards, such as `RunCard.read` and `DelphesCard.read`,
  refuse a card that their parser refuses with an `InvalidFileError` that names
  the path and the kind of card, such as "is not a valid run card: Malformed
  PDG mapping: '{25: }'", where they raised a `ValueError` without the path.
  (#224)
- `MadGraphVersionFile.read` refuses a line that is not an entry with an
  `InvalidFileError`, "is not a valid MadGraph version file: line 2: …", and
  `MadGraphVersionFile.from_text` reads the entries of a text. (#224)
- `LHEFile.read` and `Banner.read` refuse invalid content with an
  `InvalidFileError` that names the path, such as "is not a valid LHE file: it
  has no <init> block" or "holds no valid MadGraph banner: the event count is
  missing", where `Banner.read` raised a `ValueError` without the path. (#225)
- `UFOModel.read` and `omphjc project init` refuse a directory that they cannot
  read, or a symbolic link in it, with a `MissingFileError` or an
  `UnreadableFileError` that names the entry, where they raised Python's
  `NotADirectoryError` or `PermissionError`, or a `ValueError`. (#229)
- `ROOTFile` and `DelphesROOTFile` refuse a file that is cut short, is not a
  ROOT file, holds a damaged ZLIB block or lacks the tree or a branch that the
  read needs with an `InvalidFileError` that names the path, such as 'has no
  tree "Delphes"'. (#226)
- A refusal of a value in a catalogue, a task record or a job file names the
  key of the value, or of the list that holds it, as a TOML key path such as
  `` `processes.HToBB.run_card` ``. (#238)
- `omphjc doctor` checks the path that a task was given for each input
  against what the input reads, under "Input paths of the tasks", in place of
  the paths among the settings of a task, and reports every problem of a path
  given to a task as its program under "Programs". (#239)
- `Task.prepare` refuses an input path at which nothing is with a
  `MissingFileError`, and one of another kind, such as a directory where a file
  is read, or one that cannot be read, with an `UnreadableFileError`; each
  error names the input and the task. (#239)
- A task of a class with a setting whose type holds a path, declared on the
  class or inherited, is refused when it is made, since a task is given a file
  by its path as an input. (#239)
- A path under a regular file is reported as one that does not exist, with a
  `MissingFileError` where it is read, so an optional path there is taken as
  absent. (#240)
- `Task.run_protocol` refuses a run that left out an output with the last lines
  of its log, so `MadGraphGeneration`, `PythiaShower` and `DelphesSimulation`
  no longer check for their event file themselves. (#248)
- A `FileReadError` has a `subject` and a `remedy`, which its message gives
  before the path and on a line of its own after the problem, as in
  "`` `processes.TTBar.madspin_card` ``: /work/madspin/TTBar.dat does not
  exist." followed by "Restore the file, or change the path in the
  catalogue."; `FileReadError.with_context` adds them to an error. (#250)
- `CatalogueError` is an `InvalidFileError`, with a message such as
  "/work/jetclass.yaml is not a valid catalogue: …". (#250)
- `Task.default_input_path(name)` replaces `Task.default_input_paths()`, so the
  path that the catalogue names for an input is looked at only when the task is
  given no path for it. (#250)
- `Program.find` raises a `MissingFileError` or an `UnreadableFileError` for a
  given path that cannot be run, where it returned `None`. (#250)
- `RecordFile.read` takes `required=False`, which gives `None` where nothing is
  at the path, and ends the refusal of invalid content with the `remedy` of the
  record class. (#250)
- `omphjc doctor` gives one remedy for each of its checks of paths, "Paths of
  the catalogue", "Programs" and "Input paths of the tasks". (#250)
- `TaskIO.place` refuses to overwrite an existing file or follow an existing
  link at the destination of an input copy. (#250)
- `ChangedConfigurationError` advises restoring only the files that are missing
  or have been modified, by name when the system does not let omphjc read the
  others. (#250)
- `Task.upstream` holds the names of the upstream tasks to read, each read by
  every input of its class, and `Task.input_tasks` names the task of one
  input, where `upstream` took a mapping by input. (#251)
- A `task.json` whose `settings` hold a name that is not a setting of the
  class of its task is refused with the key, such as `settings.n_events`.
  (#251)
- `TaskInput.find_file` and `TaskInput.current_fingerprint` take the records
  of the job as a fourth argument, `records`. (#252)
- A stage command, `MCProduction.job` and `Job` refuse a job that is not
  specified in its project; specify it first with `omphjc job specify`. (#257)
- `MCProduction.jobs` gives the specified jobs of a project, where it gave the
  jobs that had run. (#257)
- A stage command names its tool: `omphjc generate madgraph`,
  `omphjc shower pythia` and `omphjc simulate delphes` replace
  `omphjc generate`, `omphjc shower` and `omphjc simulate`, which now list the
  tools of their stage. (#259)
- `TaskIdentity` refuses a stage, a tool or a tag that is not in lowercase,
  so that the name of a task names one directory on every operating system.
  (#260)
- `MadGraphGeneration` writes MadGraph's process directory as `process/` in
  its task directory, in place of a directory named after the process, so the
  event file and the cards of a generation have new paths. (#262)
- `task.json` names, for each input read from a task, the output of that
  task that was read (`TaskFile.output`; schema 11, a record written before is
  refused). (#263)
- `TaskStatus` names every status of a task: `not run`, `failed`,
  `interrupted` and `running` replace `NOT_DONE`, and `upstream stale`,
  `stale` and `accepted` judge a task by the tasks it read from. (#264)
- A task command and `omphjc clean` hold the lock of each task they change
  and refuse at once while another process holds it, `--force` included;
  `--no-lock` goes without it on a file system without locks. (#269)
- `Task.validate` refuses an artifact or an output whose first name, in any
  letter case, is one that every task uses, such as `omphjc-lock` or `logs`.
  (#269)
- The README, `docs/guide.md` and `docs/reproducibility.md` call what a task
  command runs in a job a task, and say program only for an executable such as
  `DelphesPythia8`. (#272)
- A task class states the programs and Python packages that it uses in
  `Task.software`, each run records the version of omphjc and what it found of
  each in `task.json`, and a kept result made with another version gives a
  `SoftwareVersionWarning`. (#273)
- A `default_factory` of one argument given to `omphjc.schema.field` takes the
  object, so that a default may depend on its other fields
  (`Schema.default_value`), and `field` takes `kw_only`, `init`, `repr` and
  `metadata`. (#274)
- `Task` is a `Schema` whose fields are parameters, recorded in `parameters`,
  settings, made with `omphjc.jobs.setting`, or fields made with `unrecorded`,
  so `Task.parameters` and `Task.settings` are properties and `task.json`
  records each field once (schema 14, a record written before is refused).
  (#275)
- Tasks can record structured parameters and restore their nested fields
  exactly, preserving explicit nulls and distinguishing booleans from numbers.
  Use `field(comparator=...)` to define when two values are equivalent for
  reuse and retries. Import `JSONFile` from `omphjc.formats` and use
  `JSONFile.as_json_value` in place of `omphjc.schema.as_json_value`. (#277)
- Project setup now copies files named inside nested catalogue blocks.
  Use dotted field names such as `inputs.card` to resolve them. (#279)
- MadGraph rejects blank or multiline settings, repeated names and run-card
  commands that could replace the event count or seeds. (#280)
- Rename `PythiaCmnd.from_process` to `PythiaCmnd.from_spec`. Change
  `overrides=changes` to `settings=changes` for individual updates or use
  `settings=Replace(values)` for a complete selection. (#281)
- Read Fortran exponents in MadGraph run cards and banners with the shared
  numeric parser. Reject nonfinite cross sections and uncertainties. (#283)
- Merge run-card settings by name and particle code. Each tool checks the
  numbers it uses, including quoted values and Fortran exponents. (#284)
- Check the selected model and MadSpin setup when MadGraph uses them.
  Other catalogue entries can still be inspected. (#285)
- Apply nested defaults with `Schema.defaults_from_dict()` and
  `from_dict(..., defaults=...)` in place of `shared_from_dict()`
  and `shared=`. (#286)
- Import `MadGraphConfig` and `MadGraphProcess` from
  `omphjc.tools.madgraph.config` to describe a generation. (#287)
- Replace `matching` with `run_card.ickkw` (0 or 1) and set
  `JetMatching:merge` in Pythia for MLM-matched samples. (#288)
- Move generator settings into `madgraph` and initialize a new project
  from the updated catalogue. In Python, read `spec.madgraph.uses_madspin`
  in place of `uses_madspin(spec)`. (#289)
- Build MadGraph cards with `from_config(spec.madgraph)`. For process and
  MadSpin cards, also pass `base_dir=spec.base_dir`. Import `InputCard`
  from `omphjc.formats`. (#290)
- Allow a catalogue entry without a `madgraph` block for samples generated
  elsewhere. (#291)
- Task subclasses can declare search directories and file paths in
  `configured_input_locations()`. Rename `default_input_path(name)` to
  `resolve_default_input_path(name)` for the per-input lookup. An explicit
  path in `input_paths` still takes precedence. (#294)
- Record the generation process, run card, MadSpin choice and default input
  locations in `task.json`. Derive Pythia matching from the generation that
  supplied the events. Schema 15 keeps inherited settings separate from
  explicit choices. Move older jobs aside and rerun them. (#295)
- Read `spec.madgraph.mlm_matched` for a sample with MadGraph. For a run
  card alone, import `is_mlm_matched` from `omphjc.tools.madgraph.config`
  and pass the mapping. This replaces `is_mlm_matched(spec)` in
  `omphjc.tools.pythia.cmnd`. (#297)
- Preview a Pythia command file with `PythiaShower.preview(spec, ...)` in
  place of `PythiaCmnd.from_spec(spec, ...)`. For complete settings use
  `PythiaCmnd.from_settings`. A preview checks that each supplied setting
  is a scalar, just as a shower does. Import `ShowerStatistics` from
  `omphjc.tools.pythia.shower_statistics`. (#298)
- Use `omphjc.adapters.madgraph_pythia.derive_mlm_settings` for a matched
  generation. It returns only missing Pythia settings. The shower decides
  when to apply matching defaults and checks the veto. This replaces
  `omphjc.tools.pythia.cmnd.resolve_matching`. Import `MATCHING_SCALE_FACTOR`
  and `DERIVED_MATCHING_SETTINGS` from the adapter. Duplicate spellings of
  a required run-card key now raise `ValueError`. Use
  `read_flag(settings, "JetMatching:merge")` in `omphjc.tools.pythia.cmnd`
  in place of `matching_enabled(settings)`. An absent flag returns `None`
  and an explicit `off` returns `False`. (#299)
- Move `pythia`, `pythia_matching` and `delphes_card` to `pythia.settings`,
  `pythia.matching_defaults` and `delphes.detector_card` in `common` and
  individual samples. [Migrate the source catalogue](README.md#migrating-a-catalogue)
  and initialize a new project. Task records stay at schema 15. (#300)
- To change a MadGraph or Pythia setting of the catalogue in an entry, a task or
  with `--set`, spell its name as the catalogue does, since another capitalization
  is now an error. (#301)
- The shower writes `JetMatching:setMad = off` also when its settings leave the
  flag out, and refuses a setting that turns it on. (#302)
- `omphjc.jobs.run_option` and `Task.run_options` replace `setting` and
  `Task.settings`, and `task.json` names them `run_options` in schema 16, so
  move older jobs aside and run them again. (#303)
- `task.json` keeps the given parameters of a task apart from the derived
  ones in schema 17, as `parameters.given` and `parameters.derived`, so move
  older jobs aside and run them again. (#305)
- `PythiaShower` holds all its Pythia settings in `settings`, which
  `prepare()` completes, in place of `pythia_settings` and
  `resolved_pythia_settings`. (#306)
- A shower given a complete mapping with `Replace` still adds the matching
  settings that the mapping leaves out. (#306)
- The settings that a task holds, such as `MadGraphGeneration.run_card`, are
  read-only, and `|` merges their nested mappings as the constructor does.
  (#307)
- `max_depth` replaces the argument `recursive` of `merge_mappings`. (#307)
- A shower refuses matching settings that contradict each other or the
  generation of its events, so move `JetMatching:etaJetMax` from
  `pythia.settings` to `pythia.matching_defaults` in your catalogue. (#309)
- `omphjc generate madgraph` refuses more than 1,000,000 events, the number to
  which MadGraph lowers a larger request. (#312)
- `task.json` has the seed beside the job number and no longer among the
  parameters (schema 18), so move older jobs aside and run them again. (#316)
- A job takes its seed from its `job.json` once a task has run in it, so a job
  copied to a project with another `seed_offset` keeps its seed. (#315)

### Removed

- The module `omphjc.workspace` (`Workspace`, `ProgramWorkspace`, `Run` and
  `ProgramRun`) is removed, since a task carries out each run in its own
  directory with `Task.run`. (#148)
- `omphjc.root_io.count_entries` is removed; the `n_entries` of a `ROOTFile`
  object is the entry count of its tree. (#152)
- The module `omphjc.runs` is removed; `RunResult` and `EVENTS_OUTPUT` are
  imported from `omphjc.jobs`. (#158)
- `get_process` and `process_names` are removed from `omphjc.processes`;
  `find_process` and `default_catalogue` take their place. (#188)
- `Job.read_record` is removed; a job reads the record of one of its tasks by
  the task's name with `Job.get_task_record`. (#171)
- `omphjc.programs.run_program` and the `enabled` parameter of
  `RaisedOpenFileLimit` are removed; `ProgramSession.run` runs a program and
  returns nothing. (#186)
- `omphjc.stamps.require_stamp` is removed; `read_stamp` gives the stamp of a
  directory, with its owner and details. (#189)
- `PathKind` is removed from `omphjc.schema` and `omphjc.processes`; a path
  field states its kind as a string, `kind`, and checks a path with
  `matches_kind`. (#191)
- `omphjc.programs.find_program` is removed; `Program.find` finds a program
  on PATH or at a given path, and `Program.path_problem` says why a path
  cannot be run. (#212)
- `Card.description` is removed, since nothing reads it. (#228)
- `PathStatus`, `PathProblem` and `is_executable_file` are removed from
  `omphjc.file_access`, with `PathField.matches_kind`, `PathField.problem`,
  `PathField.resolved_path`, `ProcessSpec.resolved_paths` and
  `Program.path_problem`; `validate_path` checks a path. (#250)
- `RecordFileError`, `ProjectRecordError`, `TaskRecordError`,
  `ActiveProjectError` and `RecordFile.read_error` are removed; a record that
  cannot be read is refused with a `MissingFileError`, an `UnreadableFileError`
  or an `InvalidFileError`. (#250)
- A job no longer writes `manifest.json`, and `Manifest`, `TaskSummary` and
  `Job.manifest` are removed; `omphjc status NAME --job-id N --all` lists the
  tasks of a job. (#266)
- `Task.program`, the setting `program_path`, `ProgramNotFoundError` and the
  doctor's check of programs are removed; a task states `Task.software`, is
  given `program_paths` by program name, refuses missing software with a
  `SoftwareNotFoundError`, and the doctor checks its software. (#273)
- Remove the `omphjc.processes` re-exports of `PathField` and `Scalar`, both
  available from `omphjc.schema`. (#285)
- Pass Pythia changes through `PythiaShower(settings=...)` in place of
  `overrides`. The run supplies the input file, event count and seed. (#295)
- Remove `Task.upstream_tasks()`; call `Task.prepare()` and read
  `Task.input_sources` instead. (#304)

### Fixed

- The usage that `task.json` records for an interrupted run includes the
  processor time and peak memory of the program that the interrupt stopped.
  (#184)
- A task that `Job.tasks` makes again from its record has each setting with the
  type of its field, such as a tuple or a path, and a recorded setting of
  another type is refused. (#161)
- `RecordFile.write` and `seal` remove their temporary file when a write
  fails, and `write_stamp` creates no stamp from details that JSON cannot
  write. (#185)
- `read_stamp` reads the stamp with `JSONFile.read(follow_symlinks=False)`,
  and reports a stamp that cannot be read with an `UnreadableFileError`.
  (#237)
- `MadSpinCard` reads the `define` and `import model` commands of a MadSpin
  card, so two cards that define a multiparticle differently or import
  different models no longer have the same fingerprint. (#147)
- The refusal of a path that a catalogue names says that the path does not
  exist when nothing is there; it said "is not a file" or "is not a
  directory" in that case too. (#132)
- `task.json` records a run that `SIGTERM` or a keyboard interrupt ended as
  `interrupted`, not `failed`. (#69)
- A run that a newer run of its stage replaced raises `ReplacedRunError` and
  leaves that run's record in place. (#69)
- A model copy cut short in `generate_events` is sealed with the run's other
  artifacts, so the next run deletes it instead of setting it aside. (#20)
- `omphjc generate` derives the seeds of MadGraph's unweighting and MadSpin's
  decays from the job seed instead of one fixed seed shared by every job. A
  seed therefore no longer reproduces events generated before this change.
  (#30)
- `omphjc generate` raises the open-file limit while MadGraph runs, so that a
  run with many channels also unweights its events from the job seed. (#30)
- `omphjc simulate` seeds Delphes with the job seed also when the detector card
  sets `RandomSeed` itself. (#37)
- On Windows, rerunning a stage sets aside what the earlier run left instead of
  deleting it, since a folder's `ctime` there does not show changes. (#40)
- `ProcCard` joins the lines of a command that MadGraph writes on several
  lines, so the fingerprint of an event file does not depend on the directory
  of its job. (#52)
- `read_catalogue` raises a `CatalogueError` that names the file for a
  malformed catalogue, including `definitions` or `processes` that are not
  lists of strings, and `omphjc --catalogue` reports it without a traceback.
  (#62)
- `read_catalogue` refuses a top-level key other than `common` and
  `processes`, and a `matching` that is not a boolean, so a quoted `"no"` no
  longer turns matching on. (#63)
- The catalogue's `common.definitions` name every flavour of `p` and `j`, so
  that HToCC keeps its charm-initiated production on MadGraph 3.8.1, and
  `omphjc check-cards` compares the multiparticles that the `define` commands
  leave, which `omphjc.tools.madgraph.multiparticles.Multiparticles` reads as
  MadGraph does. (#86)
- `read_catalogue` refuses a value of the wrong type, such as a `seed_offset` of
  `1.7`, naming the entry and the key, instead of converting it. (#114)
- A time limit that is not positive is refused before the run is recorded;
  it was recorded as a failed run. (#134)
- A task of a project made with `omphjc project init --symlink` reads a linked
  file of `config/` where the project has it; it was copied into the task's
  `inputs/` at every run. (#175)
- `Task.run` records a run as failed when `task.json` cannot hold its result;
  such a run stayed recorded as running, or was recorded as done in a
  `task.json` that could not be read. (#176)
- The check of a kept result reads only the record of each upstream task
  that the run read (`UpstreamInput.current_fingerprint`); a record of
  another task of the job that could not be read, or whose settings did not
  fit its class, stopped it. (#182)
- `JobIdentity.read` refuses a `job.json` whose process, job number or seed is
  not of its type, such as a `job_id` of `"1"` or `1.0`, naming the file and
  the key, instead of failing later or accepting it. (#193)
- `omphjc project init` and the reading of `project.json` refuse a path in
  `config/` that would leave it on another operating system, with a component
  holding `\`, starting with a drive such as `C:` or made only of dots and
  spaces; a project made earlier with such a name can no longer be opened.
  (#199)
- `NameRule` refuses a name that Windows reserves for a device, such as `nul`,
  `aux.tcl` or `nul:`, so that a process or model name, a path that
  `project.json` or `task.json` records or the file of a task input cannot
  name a device on Windows. (#200)
- `Task.run` refuses an input path that `task.json` could not be read back
  with, such as `cards/aux.tcl` or a name holding `\`, before it replaces the
  record of the task; a forced run left a record that could not be read.
  (#200)
- `YAMLFile.read` refuses a value that YAML cannot make, such as the date
  2026-02-30 or `!!bool maybe`, with a `yaml.YAMLError`. (#201)
- `RecordFile.read` and the `read` of `JSONFile`, `YAMLFile`, `TextFile` and
  `BinaryFile` refuse a path that is not a regular file or cannot be read, such
  as a `job.json` that is a directory or a named pipe, without waiting on a
  pipe. (#202)
- `ProjectRegistry` refuses an entry or a record of the active project that it
  cannot read, such as a directory in its place, where it took the project for
  unregistered or inactive, and an active record whose name is not text. (#203)
- `Project.configuration` lists every file of `config/` that differs from
  `project.json`, a file that it cannot read included, where it stopped at a
  changed catalogue or raised the system's error. (#204)
- `RecordFile.read` and the `read` of `JSONFile`, `YAMLFile`, `TextFile` and
  `BinaryFile` refuse a file that the system fails to read once it is open,
  such as on an input/output error, where the system's error escaped. (#204)
- `MCProduction.jobs` and `Job.tasks` refuse a directory of the project that
  they cannot list or search, where they passed over the jobs and tasks in it,
  and a `job.json` or `task.json` that is a symbolic link to nothing. (#209)
- `Task.run` leaves the record of a task as it was when the manifest of its job
  cannot be made, where it recorded a run that never started. (#209)
- `TaskRegistry` refuses an entry point of `omphjc.tasks` that cannot be
  loaded for any reason, such as one naming a class that its module lacks,
  with an `ImportError` that names the entry point. (#210)
- `omphjc.schema.convert` refuses an integer too large for a float, which a
  catalogue or a `task.json` can hold, where it raised an `OverflowError`.
  (#210)
- The tables and notes of `omphjc doctor` and `omphjc project init` write a
  character that a terminal cannot show, such as a line break or a null
  character in a path, as its escape, where it split a row or stopped the
  command. (#210)
- Every command of `omphjc` writes a character that the encoding of its
  output lacks, such as a Chinese letter in a path on an output encoded as
  cp1252, as its escape, where it stopped with a `UnicodeEncodeError`. (#210)
- `TaskRecord.read` refuses a `task.json` whose settings, parameters, inputs
  or outputs are not a JSON object, with a `TaskRecordError` that names the
  field. (#210)
- A process whose models directory, or the directory of its model in it, is a
  file is refused, where MadGraph loaded its own model in place of the
  catalogue's. (#233)
- `omphjc processes show` and `omphjc check-cards` report a path of the
  catalogue that is missing or of another kind as an error, where they printed
  a traceback. (#233)
- A stage refuses a program path that is not an executable file before its
  run, and says so. (#212)
- A stage and `omphjc doctor` name a program path that is a named pipe, a
  socket or a device by what it is, and the doctor asks to make the path
  executable only when it is a regular file that may not be run. (#234)
- `omphjc doctor` writes a line break of a path in its remedies as its
  escape, as it does in its tables. (#249)
- `omphjc doctor` names each path of the catalogue and each input path that
  is to be restored, and gives no remedy for one that it cannot read. (#249)
- `omphjc project list` refuses a registry of projects that it cannot read,
  where it reported that no project is registered. (#219)
- A format refuses a path that holds a null character, and a failed `fstat`,
  `seek` or `tell` of the file it opened, with an `UnreadableFileError` that
  names the path, where Python's error named none. (#220)
- A task names itself and its input when the path of a path input cannot be
  read, such as under a directory that cannot be searched, where it raised a
  `PermissionError`. (#235)
- The readers of the files of the tools, such as `LHEFile.read` and `Card.read`,
  refuse a path that is not a regular file, such as a directory or a named
  pipe, without waiting on it. (#221)
- `omphjc project init` and `omphjc project realize` refuse a file to copy that
  is not a regular file, where they waited on a named pipe. (#221)
- `YAMLFile.read` refuses a value that its tag cannot hold, such as `!!int ""`,
  with an `InvalidFileError` that gives its line and column, where an empty
  `!!int` or `!!float` value raised an `IndexError`. (#223)
- `RunCard.read` refuses a PDG cut that is not a number, and `DelphesCard.read`
  a value that is not a Tcl list, with an `InvalidFileError`, where they raised
  a `TypeError` and a `TclError`. (#224)
- `omphjc check-cards` names the reference launch script that sets a value it
  cannot read, where it gave only the value. (#224)
- `Banner.read` and `omphjc shower` name the event file whose gzip data is cut
  short or damaged in their error, where they raised an `EOFError` or a
  `zlib.error` without it. (#225)
- `Banner.read` reads a subprocess error whose square a float cannot hold,
  where it raised an `OverflowError` or counted the error as zero. (#225)
- `omphjc shower` deletes its copy of the generated events when the copy fails,
  where it left part of the copy in the directory of the task. (#225)
- `omphjc shower` and `omphjc simulate` name a ROOT output that is cut short or
  holds a damaged ZLIB block in their error, where they printed a traceback.
  (#226)
- `omphjc delphes show` and `omphjc delphes compare` report a card that cannot
  be read or is not a valid Delphes card as an error, where they printed a
  traceback. (#227)
- `omphjc project register` reports a user directory or a registry folder of
  projects that is not a directory as an error, where it printed a traceback.
  (#241)
- A stage command reports a directory in the place of a task's `task.json` as
  an error before the task runs, and an output under a regular file as
  missing, where it printed a traceback for each. (#242)
- `omphjc generate`, `shower` and `simulate` report what their program left at
  the path of its event file when that is not a file, such as a directory,
  where they said that the program wrote no event file. (#248)
- `omphjc project init` refuses a name whose registry entry is a symbolic link to
  nothing before it writes the project, where it wrote the project and then
  failed to register it. (#244)
- `Task.read` reports a loop of symbolic links at the path it is given as a
  file that cannot be read, where Python 3.10 to 3.12 raised a `RuntimeError`.
  (#245)
- A command run in a directory whose `project.json` cannot be read, such as a
  directory or a symbolic link to nothing in its place, refuses that file,
  where it opened a project in a directory above. (#250)
- `omphjc project init` refuses a `project.json` that cannot be read in the
  directory of the new project before it copies a file. (#250)
- A stage command refuses a Delphes card that is no longer a file, such as a
  directory in its place, when it checks whether a done task is out of date,
  where it took the card as removed. (#250)
- `MadGraphGeneration` given a model or a MadSpin card by its path no longer
  fails when the path that the catalogue names for that input leads to
  nothing. (#250)
- A stage command names the output whose size the system does not let it read
  after its run, and a command that lists a directory names the directory
  whose listing fails part of the way, where each printed a traceback. (#250)
- `omphjc project init` and `omphjc project list` report a project directory
  that cannot be searched, where each printed a traceback. (#250)
- A `project.json` whose `configuration.files` is not a mapping of paths to
  fingerprints is refused as invalid content, where it raised an
  `AttributeError`. (#250)
- A stage command whose program fails reports that failure when the log cannot
  be read, where the error of the log replaced it. (#250)
- `ProgramNotFoundError` gives no advice to correct a program path that the
  system does not let omphjc look at. (#250)
- `omphjc check-cards` refuses a directory of reference cards that cannot be
  listed, where it compared the run card without its launch scripts. (#250)
- `TaskIO.place` refuses an input from outside the project whose kind has
  changed since preparation. (#250)
- An `IntegerRanges` of more than `sys.maxsize` integers is true, where
  testing it raised an `OverflowError`. (#255)
- `Task.prepare` reads each record of the job once, where two inputs that
  read one task could take their files from two versions of its record.
  (#252)
- `RecordFile.create` writes a new record so that it is complete as soon as it
  is there, where a second task of a job could read an empty `job.json`.
  (#253)
- A done task is compared with the output of its upstream task that its
  record names, where it took the output that its class reads now. (#263)
- `omphjc.numeric.require_number` refuses an integer too large for a float
  as a number that is not finite, where it raised `OverflowError`. (#270)
- `YAMLFile.read` and `YAMLFile.from_text` report repeated explicit keys and
  their locations by default. Pass `case_sensitive=False` to ignore case
  when comparing string keys, or `check_duplicate_keys=False` to skip the
  check for one read. (#276)
- The Pythia preview and shower share settings and reserve the run controls,
  and the shower reports matching efficiency only with the veto on. (#281)
- Validate a saved nested schema before applying its converter. When a
  mapping update fails, distinguish errors in defaults from errors in
  supplied keys. (#292)
- Even with `--force`, a rerun refuses to remove a path needed by an input,
  including a hard link reached through another Unicode spelling. (#293)
- A shower warns about a disabled matching veto before replacing a completed
  run, so a warning treated as an error preserves earlier events. (#295)
- The shower now uses the matched jet count reported by MadGraph for
  `JetMatching:nJetMax`. Previews count `2j` as two jets and ignore
  comments and particle exclusions. (#295)
- A run-card value that holds an equals sign, such as the one of
  `systematics_arguments`, is read under the right name, which gives run cards
  and LHE files new fingerprints. (#311)
- A negative `seed_offset` is refused, since a job with the seed 0 let MadGraph
  and Pythia choose a seed of their own. (#315)
