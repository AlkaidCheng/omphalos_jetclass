# omphjc

Sample generation for JetClass-style jet datasets with two detector
simulations: Delphes, as in the original JetClass production, and Parnassus.
One set of generated events feeds both, so the two detector responses can be
compared on identical physics.

The pipeline is MadGraph5_aMC@NLO → Pythia 8 → Delphes. The shower runs as
`DelphesPythia8` with a card that writes only the generator record, so the
showered events exist on their own before any detector is simulated; Delphes
then runs the official JetClass card on that record. Parnassus, still to come,
will simulate the same record once the hadrons with cτ above 10 mm are put
back as final particles, the convention Parnassus was trained with.

## Pipeline

![The omphjc pipeline: catalogue → MadGraph → Pythia 8 shower → Delphes simulation, with the Parnassus simulation and the JetClass ntuple planned](docs/pipeline.svg)

| Step | What it does | Configuration it reads | What it writes |
|---|---|---|---|
| Process catalogue | Supplies shared defaults and per-process choices for MadGraph, Pythia and Delphes | `config/jetclass.yaml` | a `ProcessSpec` for each sample |
| MadGraph5_aMC@NLO | Generates the hard process (and MadSpin decays) at parton level | process and launch scripts written from the catalogue | `events.lhe.gz`, the banner (cross section, seed, run card as used) |
| Pythia 8 shower | Showers and hadronises with Pythia 8 inside `DelphesPythia8`, using matching information from the generation that supplied the events | `pythia.cmnd` with the resolved settings and run controls, plus the card that writes only the generator record | `particles.root` with the full generator record in its `Particle` branch |
| Delphes simulation | Runs the detector card on the showered events with `DelphesROOT`. Use `--force` to replace the simulation or `--tag` to try another card alongside it | The seeded detector card from `delphes.detector_card` or `--card` | `delphes.root` |
| Parnassus simulation *(planned)* | Simulates the detector response with Parnassus on the same showered events, with the hadrons of cτ > 10 mm kept final | — | `parnassus.root` |
| ntuple *(planned)* | Builds the JetClass jet table (jets, labels, constituents) from the Delphes output | — | `jetclass.parquet` |

Dashed boxes in the diagram are not yet available, and the sections below
cover the rest. A job goes through the stages of the pipeline, `generate`,
`shower` and `simulate`, and carries out each one as a task, which uses one
tool of the stage and records what it did in a directory of the job. Each
tool of a stage has a command: `omphjc generate madgraph`,
`omphjc shower pythia` and `omphjc simulate delphes`. The jobs live in a
project, a named output directory that `omphjc project init` makes with its
own copy of the catalogue, and `omphjc job specify` names the jobs of the
project before they run (see [Running a job](#running-a-job)).

New to MadGraph, Pythia or Delphes? [The guide](docs/guide.md) explains what
each of them does, the syntax of the files it reads, and where each catalogue
key ends up.

## Installation

omphjc needs Python 3.10 or later with Tcl support, through which `tkinter`
reads Delphes cards. Its Python dependencies are installed with it:

| Package | Used for |
|---|---|
| click | the commands |
| PyYAML | the catalogue |
| numpy, awkward, uproot | reading event files |

Installing from source compiles a C++ extension, which writes Parnassus's
input, so it needs a C++17 compiler with a standard library that formats
floating-point numbers: libstdc++ from GCC 11, libc++ 14 (on macOS, building
for macOS 13.3 or later), or the library of MSVC 2019 16.4, or a later one.

Generating events also needs MadGraph5_aMC@NLO, Pythia 8 and Delphes,
installed separately:

| Software | Version | Used by |
|---|---|---|
| MadGraph5_aMC@NLO | 3.8.1 or later | `generate madgraph` |
| Pythia 8 | 8.312 or later | `shower pythia`, through `DelphesPythia8`, the program of Delphes that runs Pythia 8 |
| Delphes, built with Pythia 8 | 3.5.1 or later | `shower pythia` (`DelphesPythia8`) and `simulate delphes` (`DelphesROOT`) |

From a checkout:

```
pip install -e .
```

### With conda

`environment/environment.yml` describes an environment with all of them but
MadGraph, from conda-forge: Python 3.12 with Tcl/Tk, Pythia, Delphes, the
Fortran compiler MadGraph builds its processes with, the C++ compiler that
builds omphjc's extension, and the Python packages omphjc uses.

```
conda env create -f environment/environment.yml
conda activate omphjc
pip install -e .
```

MadGraph comes from its own release (https://launchpad.net/mg5amcnlo): unpack
it and put its `bin/` on `PATH`. Setting `auto_update = 0` in its
`input/mg5_configuration.txt` keeps it from stopping a run to ask about an
update.

### In a container

Each release of omphjc comes with an image that holds the environment above,
MadGraph 3.8.1 and omphjc, `ghcr.io/alkaidcheng/omphjc:<version>`.
`/opt/omphjc/packages.txt` in the image, also attached to the release, lists
the version of every package in it. Commands run in `/work`, so mount the
directory to work in there:

```
docker run --rm -v "$PWD":/work ghcr.io/alkaidcheng/omphjc:<version> omphjc processes
```

With podman-hpc, as on HPC systems that run containers without Docker:

```
podman-hpc pull ghcr.io/alkaidcheng/omphjc:<version>
podman-hpc run --rm -v "$PWD":/work ghcr.io/alkaidcheng/omphjc:<version> omphjc processes
```

`environment/Dockerfile` builds the same image from a checkout:

```
docker build -f environment/Dockerfile -t omphjc .
```

## Configuration

Everything a run reads, and the official JetClass cards it can be compared
with, lives in `config/`:

```
config/
├── jetclass.yaml                      the process catalogue
├── models/                            MadGraph models (UFO), one folder each
│   ├── heft/                          model files and restriction cards (parameter values)
│   └── heft_c_mass_jetclass/
├── madspin/                           MadSpin cards
├── delphes/                           Delphes cards
├── references/                        official cards, for comparison
│   ├── jetclass/                      JetClass cards
│   │   ├── <process>/                 gridpack cards: proc, run, param, pythia8, launch, MadSpin
│   │   ├── delphes_card.tcl
│   │   └── LICENSE
│   └── delphes/                       Delphes's CMS card, from which the JetClass card is adapted
│       ├── delphes_card_CMS.tcl
│       ├── LICENSE
│       └── COPYING
├── PROVENANCE.md                      origin of every file taken from elsewhere
└── checksums.json                     SHA-256 hash of each of those files
```

`jetclass.yaml` groups defaults by tool under `common`. Each entry under
`processes` can change the defaults for one sample (see
[Adding a process](#adding-a-process)). For example, this sample inherits the
detector card and the beam setting, and changes one Pythia setting.

```yaml
common:
  pythia:
    settings:
      Beams:frameType: 4
      Check:epTolErr: 0.01
    matching_defaults:
      JetMatching:merge: on
  delphes:
    detector_card: delphes/delphes_card_JetClass.tcl

processes:
  HToBB:
    label: Hbb
    description: Higgs to bottom quarks
    madgraph:
      model: heft
      generate: ["p p > ve ve~ h, h > b b~"]
    pythia:
      settings:
        Check:epTolErr: 0.02
```

Omitting `pythia` or `delphes` in a process has the same effect as writing
`pythia: {}` or `delphes: {}`. Both inherit the shared defaults. Each block
must be a mapping when supplied, so `pythia: null` and `delphes: null` are
invalid. Omitting `madgraph` or writing `madgraph: null` leaves the sample
without MadGraph defaults, even if `common.madgraph` is present.

In Python, `read_catalogue(path)` returns a `ProcessSpec` for each sample,
keyed by name. Its `madgraph`, `pythia` and `delphes` fields hold the
corresponding `MadGraphConfig`, `PythiaConfig` and `DelphesConfig` objects,
with `None` for an absent MadGraph block. Each class lives in its tool's
`config` module. The shipped catalogue uses these shared settings.

| Key | Content |
|---|---|
| `madgraph.models_dir` | Folder of the models imported by path, `models` by default |
| `madgraph.define` | List of MadGraph multiparticle definitions for every process, written before each entry's own (see [Models](#models)) |
| `madgraph.run_card` | Run-card defaults for entries using MadGraph |
| `pythia.settings` | Pythia settings for every process (see [Pythia settings](#pythia-settings)) |
| `pythia.matching_defaults` | Additional defaults for showers of MLM-matched events |
| `delphes.detector_card` | Delphes card of the detector simulation |

When a key occurs in both `common` and an entry, its type determines how
the two values combine.

| Value | An entry's own value |
|---|---|
| A single value or a path, such as `seed_offset` or `delphes.detector_card` | replaces the common one |
| A mapping such as `madgraph.run_card`, `pythia.settings` or `pythia.matching_defaults` | merges recursively with the common settings, with the entry taking precedence at each key |
| A list such as `madgraph.define` | is written after the common one |

Inside a tool block, `madspin_card: null` and `detector_card: null` keep the
corresponding card from `common`. Use `enable_madspin: false` to skip MadSpin
for one entry. An empty `define: []` adds no lines and keeps the common definitions.

MadGraph and Pythia ignore case in setting names, so two spellings of one
name are an error. Write MadGraph names in lowercase. For example,
`PT_MIN_PDG` and `pt_min_pdg` cannot both appear, even when they give cuts
for different particles. Combine them under one key.

```yaml
run_card:
  pt_min_pdg: {6: 20, 25: 50}
```

An entry must spell a name as `common` does. If `common` holds the cuts
above and the entry sets `pt_min_pdg: {25: 80}`, it keeps the cut of 20 for
particle 6. If the entry writes `PT_MIN_PDG`, the catalogue is refused with
both spellings in the message. Quoted particle codes such as `"25"` match
integer codes. An empty mapping in
the catalogue inherits every key. To give a cut to just some samples,
put it in their entries and leave it out of `common`.

The shipped catalogue keeps `model`, `define` and `generate` directly under
`madgraph`. You can also group them under `madgraph.process`. Choose one
layout per block, even when two spellings would agree. Keep `run_card`
and paths alongside `process`. For example, these two entries are equivalent.

```yaml
madgraph:
  model: sm
  generate: ["p p > z"]
  run_card: {ptj: 10}
```

```yaml
madgraph:
  process:
    model: sm
    generate: ["p p > z"]
  run_card: {ptj: 10}
```

Import `MadGraphConfig` and `MadGraphProcess` from
`omphjc.tools.madgraph.config`. Each entry using MadGraph supplies its own
model and process expressions.

In Python, `config.to_dict()` uses the first layout and
`config.to_dict(flatten=False)` uses the second. Both include defaults.
`MadGraphConfig.from_dict()` accepts either dictionary. Pass `flatten=True`
to require flat process keys or `flatten=False` to require a `process` block.
Only fields marked for flattening change layout.

Use these dictionaries in Python. The run card and the Pythia settings in
them stay `MergedMapping` objects, so an empty run card stays empty.
`json.dumps` and `yaml.safe_dump` refuse these.
For exact restoration use the record format, which also preserves explicit
null values.

Reading the catalogue checks field types, process names and label
uniqueness. Both the preview and the generation validate the selected
MadGraph process definition.

Known numeric run-card settings accept finite decimal numbers, including
quoted values and Fortran exponents. For example, `ickkw: "1d0"` and
`xqcut: "3D1"` request MLM matching with a default Pythia `qCut` of 45.
Integer settings such as `maxjetflavor` accept `5.0` and reject `4.9`.
Booleans, arithmetic expressions and multiline numbers are invalid.
Text settings such as `run_tag: "00042"` keep their spelling.

The comments in the file identify the official card or MadGraph source
line that supplied each value.

The paths in `madgraph.models_dir`, `madgraph.madspin_card`,
`delphes.detector_card` and `reference_cards` may be absolute or relative
to the catalogue's own folder. A command looks for a file when it needs it.
For example, `omphjc processes` can list the samples even if a MadSpin card
is missing. A run that needs the card stops and names the setting. Edit your
copies in `madspin/` and `delphes/` to change the decays or detector.
`references/` keeps the originals for `omphjc check-cards` and
`omphjc delphes compare`.

An installed package carries a copy of this directory. To work from a modified
catalogue, export the configuration and point the command line at it.
`--catalogue` takes the path of a file, or the name of a catalogue that the
package includes: `jetclass`, the default.

```
omphjc config path                        # where the package's copy is
omphjc config export ./my_config          # copy it for editing
omphjc processes --catalogue ./my_config/jetclass.yaml
export OMPHJC_CATALOGUE=./my_config/jetclass.yaml   # same, for every command that takes --catalogue
```

A job runs the copy of the catalogue that its project keeps (see
[Running a job](#running-a-job)), so a catalogue edited after
`omphjc project init` applies to a new project, not to the jobs of an
existing one.

### Migrating a catalogue

Update your source catalogue in both `common` and each process that uses the
old keys. Move the two Pythia mappings under the same `pythia` block.

| Previous key | New key | Python access on a `ProcessSpec` |
|---|---|---|
| `pythia` (ordinary settings) | `pythia.settings` | `spec.pythia.settings` |
| `pythia_matching` | `pythia.matching_defaults` | `spec.pythia.matching_defaults` |
| `delphes_card` | `delphes.detector_card` | `spec.delphes.detector_card` |

For older catalogues with flat generator settings, move those settings into
`madgraph`. Rename `definitions` to `define` and the inner `processes` list
to `generate`. Remove `matching` and state the choice in `madgraph.run_card.ickkw`.

Move `JetMatching:etaJetMax` from `common.pythia.settings` to
`common.pythia.matching_defaults`. The shower of a sample without matching
refuses it in `settings` (see [Pythia settings](#pythia-settings)).

Projects retain a copy of the catalogue. Editing that copy invalidates the
fingerprint in `project.json`. Keep the original project intact and initialize
a new one with a fresh name and directory from the updated source catalogue.
For example, to check the catalogue and specify one job in the new project, run

```bash
omphjc processes --catalogue ./my_config/jetclass.yaml
omphjc project init study-v2 --dir runs/study-v2 --catalogue ./my_config/jetclass.yaml
omphjc job specify HToBB --jobs 1 --project study-v2
```

Pass `settings` to `PythiaShower` and `input_paths={"detector_card": card}`
to `DelphesSimulation` for per-task changes.

### Models

A model folder holds the model's Python files (its particles, parameters and
interactions) and its restriction cards, `restrict_<name>.dat`. A restriction
card gives every parameter of the model a value; MadGraph applies it on import
and removes the parameters set to 0, with every interaction that vanishes with
them. An entry's `model: heft-ckm` imports `models/heft/` by path, with
`models/heft/restrict_ckm.dat`, so MadGraph never downloads it; plain `heft`
uses `restrict_default.dat`. A name with no folder under `models/`, such as `sm` or
`sm-ckm`, is left to MadGraph. To run with other parameter values, add a card
such as `models/zprime/restrict_m2tev.dat` and use `model: zprime-m2tev`.
`heft` is vendored because MadGraph would download it on first use, and
`heft_c_mass_jetclass` because the HToCC charm-mass model exists only inside
the official gridpack.

MadGraph adjusts its own `p` and `j` to the quarks that are massless in the
model: MadGraph 3.1.1, which produced JetClass, did so for the b quark alone,
and 3.8.1 does so for the charm as well. Every model in the default catalogue
has a massive b (4.7 GeV), and `heft_c_mass_jetclass` a massive charm.
`common.madgraph.define` therefore names the members of both: the gluon and the
five flavours u, d, s, c and b, which is what the official cards'
`define p = p b b~` gave on 3.1.1. Left to MadGraph 3.8.1, ZToQQ would contain
no Z → bb̄ decays and HToCC no charm-initiated production. An entry can
redefine either name in its own `define` list. MadGraph reads the common
definitions first.

## Processes

```
omphjc processes              # list the catalogue
omphjc processes show HToBB   # MadGraph inputs written for one process
omphjc check-cards            # differences from the official cards, if any
```

`check-cards` compares, value by value, every process that names
`reference_cards` with those cards: it reports each physics setting that
differs from the official cards and each tracked official setting the entry
leaves out, and it lists the processes without reference cards. The
multiparticle definitions are compared by the members each multiparticle ends
up with, read as MadGraph reads `define`: the official `define p = p b b~`
adds to the `p` that MadGraph wrote at the top of the same card, so it equals
a definition that names the same particles in the same order. The default
catalogue reports no differences.

### Seeds

MadGraph, Pythia and Delphes all receive the seed of the job. A new job *n* has
the seed `seed_offset + n`. Its first task writes the seed to the job's
`job.json`, and the job keeps it from then on, also when its whole directory is
copied to another project. Each `task.json` states the seed that the task ran
with. A task that ran with another seed than its job has is refused, so copy the
whole directory of a job, not a task alone.
`seed_offset` is 0 unless the entry sets it. The default catalogue
follows the official production, which offset the n-th Higgs process by
10 000 000 × n (HToBB 10 000 000, …, HToWW2Q1L 50 000 000) and no other
process. Giving a process an offset of its own keeps its seeds apart from those
of the other processes.

## Adding a process

A process is one catalogue entry; no code changes are involved. Export the
package's configuration (`omphjc config export ./my_config`) or write a catalogue
of your own, then point the command line at it with `--catalogue`:

```yaml
processes:
  ZPrimeToTT:
    label: Zptt
    description: "$Z' \\to t\\bar{t}$ with up to one extra jet"
    madgraph:
      model: zprime-m2tev
      define: ["tops = t t~"]
      generate:
        - "p p > zp > tops tops @0"
        - "p p > zp > tops tops j @1"
      run_card: {ickkw: 1, xqcut: 40.0, pt_min_pdg: {6: 450.0}}
      madspin_card: madspin/ZPrimeToTT.dat
    pythia:
      matching_defaults: {"JetMatching:merge": on}
    reference_cards: references/zprime
    seed_offset: 60000000
```

Every entry requires a unique label and a description. Add a `madgraph` block to
generate with MadGraph. Give the model name under `model`, multiparticle definitions
under `define` and process expressions under `generate`. Omit the command words.
The first expression becomes a `generate` command and each later one an
`add process` command.
Shared MadGraph defaults apply only when the entry includes a `madgraph` block.
A production can therefore mix entries with and without MadGraph.
Omitting `madgraph` or setting it to `null` lets you list the sample and
preview its Pythia settings. Running a shower still requires an upstream
generation task that supplies the events.

| Key | Content | Default |
|---|---|---|
| `label` | Class name of the sample, unique within the catalogue | required |
| `description` | The physics, with formulas in LaTeX syntax | required |
| `madgraph.model` | MadGraph model, with an optional restriction suffix (see [Models](#models)) | required for MadGraph |
| `madgraph.generate` | List of MadGraph process lines; the first is generated and the others are added to it | required for MadGraph |
| `madgraph.define` | List of multiparticle definitions, without the leading `define`, written after `common.madgraph.define` | none |
| `madgraph.run_card` | Run-card values, added to `common.madgraph.run_card` and overriding it by name. `ickkw: 1` requests MLM matching | none |
| `pythia.settings` | Pythia settings for the sample | `common.pythia.settings` or empty |
| `pythia.matching_defaults` | Additional defaults when the generation requests MLM matching | `common.pythia.matching_defaults` or empty |
| `madgraph.madspin_card` | MadSpin card; MadSpin runs only for an entry that has one | none |
| `madgraph.enable_madspin` | Whether MadSpin runs: `false` leaves it out for an entry that has a MadSpin card, and `true` needs a card | MadSpin runs when the entry has a card |
| `delphes.detector_card` | Delphes card of the detector simulation | `common.delphes.detector_card` or the official JetClass card |
| `madgraph.models_dir` | Folder of the models imported by path (see [Models](#models)) | `models` |
| `reference_cards` | Folder of official cards that `omphjc check-cards` compares the entry with | none |
| `seed_offset` | An integer of at least 0, added to the job number to give the job's seed (see [Seeds](#seeds)) | 0 |

A value must have the type its key needs: a `seed_offset` of `1.7` or a `label`
written as a list is refused, naming the entry and the key, rather than
converted.

The generation sets `nevents` from `--events` and both `iseed` and
`python_seed` from the job seed. Leave these keys out of `madgraph.run_card`
and any `run_card` passed to the task.
Each setting must fit on one line. Names can contain letters, digits and
underscores and cannot start with a digit. A job generates at most 1,000,000
events, the most that MadGraph makes in one run.

MadGraph ignores a run-card setting that it does not know, and changes some
values that do not fit the others. After the run, the generation compares the
processes and the run card that MadGraph wrote in the event file with the ones
that it asked for, and fails if they differ:

```text
Error: MadGraph ran with other values than the parameters of generate-madgraph:
  missing run_card.ptjj: 20.0
  run_card.xqcut: expected 30.0, got 0.0
```

A setting listed as missing is one that MadGraph does not know. Every form of a
value that MadGraph reads is accepted, such as `T` for `True`. Two kinds of
values are not compared: `auto`, which leaves the choice to MadGraph, and a word
or an expression that stands for a number, such as `mz`.

A process you add provides at most a model folder (only when MadGraph does not
include the model) and a MadSpin card (only when it decays heavy particles); the
package writes the MadGraph scripts and the Pythia command file.

## Pythia settings

Events are showered inside `DelphesPythia8`, which takes a Pythia command file
rather than MadGraph's run card. `omphjc pythia show` prints the file the
package writes for a process:

```
$ omphjc pythia show ZJetsToNuNu --events 1000 --seed 1
! Pythia 8 settings for DelphesPythia8: ZJetsToNuNu
!
JetMatching:qCut = 45
JetMatching:nJetMax = 2
JetMatching:nQmatch = 5
Beams:setProductionScalesFromLHEF = on
JetMatching:merge = on
JetMatching:scheme = 1
JetMatching:coneRadius = 1
JetMatching:doShowerKt = off
JetMatching:etaJetMax = 1000
Beams:frameType = 4
Check:epTolErr = 0.01
JetMatching:setMad = off
Beams:LHEF = events.lhe
Main:numberOfEvents = 1000
Random:setSeed = on
Random:seed = 1
```

The lines are written in the order they apply: like Pythia, read a later line
as overriding an earlier one.

- The first nine lines are the MLM matching block, written only for a process
  whose run card sets `ickkw` to 1 (ZJetsToNuNu). `JetMatching:qCut` is
  1.5 × the run card's `xqcut`. `JetMatching:nQmatch` uses `maxjetflavor`.
  The shower takes `JetMatching:nJetMax` from MadGraph's reported maximum
  number of matched jets. The next six are MadGraph's fixed matching choices.
- `Beams:frameType`, `Check:epTolErr` and `JetMatching:setMad` are settings
  that MadGraph's own Pythia interface adds to every run; they are written for
  every process. `JetMatching:setMad` must stay `off`, so that Pythia takes the
  matching settings from this file and not from the event file. The shower
  writes it when the settings leave it out, and refuses to turn it on.
- The run supplies `Beams:LHEF`, `Main:numberOfEvents`, `Random:setSeed`
  and `Random:seed`. These four keys are reserved. A shower takes the file
  and count from its input and the seed from its job. For a preview use
  `--lhe`, `--events` and `--seed`. Omitting `--seed` in the preview writes
  `Random:seed = 0` (use the clock).

A shower follows the MadGraph task that produced its events. During
`prepare()` it reads the run card and `result.metadata.max_n_matched_jets`
from that task's record. Generation reads the count once from
`process/SubProcesses/proc_characteristics`. The shower can use the saved
count even after that file is gone.
For example, if a tagged generation changed `xqcut` from 30 to 40, a
shower of its events derives `JetMatching:qCut = 60`. A catalogue preview
with `omphjc pythia show` still gives 45. An explicit Pythia value wins in
either case.

A preview has no generated process. `MadGraphProcess.jet_count` estimates
the maximum from lowercase `j` labels in each hard final state. Both `j j`
and `2j` contribute two. The estimate ignores comments, decay chains,
process tags and particle exclusions (`/`, `$` and `$$`). It cannot interpret
model-specific aliases. For uppercase `J` the model determines whether case
matters, so a matched preview asks for an explicit value. For example,
use `--set JetMatching:nJetMax=2` for a two-jet sample.

Set `ickkw: 1` for MLM matching or `ickkw: 0` to disable it. An omitted
switch or another generator supplies no MadGraph matching defaults.
Choose explicitly when combining several jet multiplicities.

For a sample with MadGraph, `spec.madgraph.mlm_matched` reads just the
matching switch. With a run card alone, use `is_mlm_matched(run_card)`
from `omphjc.tools.madgraph.config`. Both treat a missing switch as zero
without adding `set ickkw 0` to the launch script.

The matching settings of a shower must agree with each other and with the
generation of its events. `omphjc pythia show` and `prepare()` check the
complete settings, whether a value comes from the catalogue, `--set` or Python.
`omphjc project init` and `omphjc doctor` check those of the catalogue.

| Generation | `JetMatching:merge` | Another matching setting, such as `JetMatching:coneRadius` |
|---|---|---|
| MadGraph, `ickkw = 1` | must be `on`, as `pythia.matching_defaults` sets it | replaces the default or derived value |
| MadGraph, `ickkw = 0` | `off` or left out | refused |
| another generator | either | needs `JetMatching:merge = on` |

A matching setting is one whose name starts with `JetMatching:`, other than
`JetMatching:merge` and `JetMatching:setMad`. To set one for every matched
sample, put it in `pythia.matching_defaults` and not in `pythia.settings`, which
also applies to the samples without matching.

With `JetMatching:doVeto = off`, Pythia leaves the jet veto of the matching to
the program that runs it. omphjc applies none, so such a shower keeps events
that the matching would drop, and the run prints a warning.

Each Pythia setting needs a nonempty value on one line. Its name starts
with a letter or digit and contains no whitespace, `=` or `::`. To change a
setting in an entry or with `--set`, spell it as the catalogue does.
`--set tune:pp=5` is an error if the catalogue sets `Tune:pp`. Repeating a
name among the `--set` options is an error too. The shower runs a single
sample, so `Main:subrun` is reserved too.
The shower checks only the run-card values it uses. A dash in
`omphjc processes` means the entry omits MadGraph. An `invalid` matching
switch is diagnosed by `omphjc processes show NAME` or `omphjc pythia show NAME`.

### Changing the settings

In `config/jetclass.yaml`, `common.pythia.settings` applies to every shower.
When the generation requests MLM matching, `pythia.matching_defaults` fills
in settings that `pythia.settings` leaves out. The shower ignores case when
it looks for them, so `--set jetmatching:qcut=60` replaces the derived
`JetMatching:qCut`. Adding matching defaults alone does not enable matching.
To change a setting, choose the scope you need.

1. The catalogue blocks themselves, in your own copy
   (`omphjc config export ./my_config`, then `--catalogue ./my_config/jetclass.yaml`).
2. A `pythia` block in one process entry, for that process only.

   ```yaml
     HToBB:
       label: Hbb
       description: Higgs to bottom quarks
       madgraph:
         model: heft
         generate:
           - "p p > ve ve~ h, h > b b~"
       pythia:
         settings:
           Main:timesAllowErrors: 100
   ```

3. For one task, pass `settings={"Main:timesAllowErrors": 100}`
   in Python or `--set Main:timesAllowErrors=100` to `omphjc shower pythia`
   or `omphjc pythia show`. Repeat `--set` for different settings.

Override `qCut`, `nQmatch` and `nJetMax` the same way. Explicit values take
precedence over the run card and the jet count reported by MadGraph.

In Python, `PythiaShower.preview` builds a command file from a catalogue
entry without a job. It takes one optional `settings` mapping.
Omitting it or passing `{}` keeps the catalogue defaults. A plain dictionary
updates individual keys. Use `Replace` for a complete selection.

```python
from pathlib import Path

from omphjc.config_paths import catalogue_path
from omphjc.processes import read_catalogue
from omphjc.schema import Replace
from omphjc.tasks import PythiaShower

spec = read_catalogue(catalogue_path())["HToBB"]
run = dict(lhe_path=Path("events.lhe"), n_events=50, seed=3)
tune = {"Tune:pp": 5}

updated = PythiaShower.preview(spec, settings=tune, **run)
replaced = PythiaShower.preview(spec, settings=Replace(tune), **run)
assert updated.settings["Beams:frameType"] == "4"
assert "Beams:frameType" not in replaced.settings
```

If you already have complete settings, pass them directly to
`PythiaCmnd.from_settings(settings, **run)` from `omphjc.tools.pythia.cmnd`.
It adds the run controls without looking up a sample.

For a shower, include every required setting in a replacement.
`Replace({})` clears the catalogue's `pythia.settings`. The run controls
still apply, and a matched sample still receives its matching defaults and
the values derived from the generation.

## Delphes cards

The shipped catalogue sets `common.delphes.detector_card` to
`delphes/delphes_card_JetClass.tcl`, a copy of the official JetClass card.
Set `delphes.detector_card` in one process to change its detector, or pass
`--card` to `omphjc simulate delphes` for one task. If neither the task nor
the catalogue names a card, the simulation uses the official JetClass card.
The shower uses a separate, fixed card that writes only the generator record.
The JetClass card adapts the CMS card distributed with Delphes for jet tagging.
It adds impact-parameter smearing for charged tracks, clusters anti-kT jets with
R = 0.8 above 500 GeV, and drops the lepton, photon, missing-energy and
flavour-tagging modules. The CMS card is included in `config/references/delphes/`.

Cards are compared as configuration, the way Delphes reads them, so layout,
comments and definition order never count as differences:

```
omphjc delphes show                    # the official card: execution path, modules, parameters
omphjc delphes show my_card.tcl        # any other card
omphjc delphes compare my_card.tcl     # differences from the official card
```

`--reference` compares against another card. From the repository root, this
lists how the JetClass card differs from the CMS card:

```
omphjc delphes compare config/references/jetclass/delphes_card.tcl \
    --reference config/references/delphes/delphes_card_CMS.tcl
```

Reading a card uses the Tcl interpreter that comes with Python (`tkinter`).

## Running a job

Jobs run in a project, a directory that `omphjc project init NAME` makes once.
A project has a name of lowercase letters, digits, `_` and `-`, and its
directory is `NAME` in the current directory unless `--dir` names another.
`project init` copies the catalogue into the project's `config/` directory,
read-only, with every file and directory that the catalogue names by a relative
path: the models directory, the MadSpin cards, the Delphes card and the
reference cards. Hidden files, such as `.DS_Store`, and the caches that MadGraph
writes into a model folder are left out. Every job of the project runs that
catalogue and reads those files, so the job commands take no `--catalogue`, and
a project keeps working when it is moved or copied to another machine. A named
path that does not exist is refused, except the models directory, since MadGraph
has the models that a catalogue does not include. A path that the catalogue
names as absolute is not copied and is read where it is; `init` lists it in a
warning, with a models directory that does not exist. A relative path that
leaves the catalogue's directory through `..` is refused. `project.json` records
the name of the project, the fingerprint of the catalogue and that of every
other file that `init` copied. A job refuses a catalogue that has been edited,
and a copied file that has been edited or removed since `init`: a changed
configuration needs a new project. Running `omphjc project init` again with the
same name and catalogue changes nothing. Another name is refused, and so is
another catalogue, naming each value that differs.

`project init` also warns when the catalogue gives a process settings that one
of its tasks refuses, such as a [matching setting](#pythia-settings) for a
sample without matching. The project keeps its own copy of the catalogue, so
correct the catalogue and start a new project from it before you run jobs.

```
omphjc project init dev --dir runs/dev                   # the jetclass catalogue
omphjc project init study --dir runs/study --catalogue ./my_config/jetclass.yaml
```

```
runs/dev/
├── project.json     the name and the kind of the project, and the fingerprint of each copied file
├── config/          the configuration that the jobs run, read-only
│   ├── catalogue.yaml
│   ├── models/      the models directory
│   ├── madspin/     the MadSpin cards
│   ├── delphes/     the Delphes card
│   └── references/  the reference cards
├── specifications/  the jobs that the project is to have, by process
└── HToBB/job_1/     a job, as below
```

With `--symlink`, `project init` links each file and directory that the
catalogue names into `config/` in place of copying it; the catalogue itself is
still copied. `project.json` records the same fingerprints as for copies, so a
job refuses a linked file that has been edited or removed, and the links save
only the space and the time of the copies. A linked project keeps working when
it is moved on the same machine. `omphjc project realize` replaces the links by
read-only copies, as before the project is copied to another machine, and
replaces none if a linked file has changed.

```
omphjc project init dev --dir runs/dev --symlink   # link the named files
omphjc project realize --project-dir runs/dev      # replace the links by copies
```

`project init` also adds the project to the registry of your projects, which
keeps the directory of each project under its name. The registry is in
`~/.omphjc`, or in the directory that the environment variable `OMPHJC_HOME`
names. A name is registered once: `project init` refuses a name that is
registered with another directory.

One registered project is the active project. `project init` makes its project
the active one, unless `--no-switch` is given, and `project switch` makes
another one active.

```
omphjc project list                # each registered project with its directory; * marks the active one
omphjc project switch dev          # make dev the active project
omphjc project current             # the name of the active project; --path prints its directory
omphjc project register runs/dev   # add a project that was copied or moved
omphjc project unregister dev      # remove the entry; the directory is kept
```

`omphjc doctor` checks a project and reports what is wrong with it, without
repairing anything. It looks at:

- the project's entry in the registry, and the record of the active project;
- each file of `config/`, against the fingerprints in `project.json`, and
  whether this version of omphjc reads the catalogue;
- every path that the catalogue names: as written, where it leads, whether it
  is the file or directory that its key names, and whether it is inside the
  project;
- the settings that the catalogue gives each process, which its tasks must
  accept;
- the jobs that have a directory, each of which must be specified;
- the paths in the settings of the tasks that have run;
- the software that the tasks use: each program that a task requires must be
  on PATH and each Python package that it requires installed, while optional
  software is only listed. The versions of a program's software are read from
  the conda environment that installed it or from MadGraph's
  `madgraph/VERSION`, and that of a Python package from its installed
  metadata. Delphes and Pythia 8 installed without conda show no version.
  Below each software, the table lists each other program file, other
  versions or absence that the latest run of a task recorded, and software
  that only a run recorded is listed too.

Each problem is listed with the way to put it right, and the command exits with
status 1 when it finds one. It finds its project as the job commands below do.

```
omphjc doctor --project dev        # check the project dev
```

A job is one process and one job number in a directory of its own,
`<project>/<process>/job_<n>/`. The jobs of a project are specified before
they run:

```
omphjc job specify HToBB --jobs 1-500 --project dev         # jobs 1 to 500
omphjc job specify HToBB --jobs 501-520,640 --project dev   # more jobs, later
```

`--jobs` takes a job number, a range `FIRST-LAST` that includes both ends, or
several of either separated by commas. A task command runs only a specified
job, so a mistyped job number is refused where it would otherwise start a new
job, and the project knows its jobs before any of them has run. The refusal
gives the command that specifies the job, with the directory of its project.
Jobs that are specified already are passed over, and the command prints the
specified jobs of the process. Specify the jobs of a batch array once, before
submitting it, and not each job from its own array element: each range is one
file under `specifications/<process>/`, and every command reads the files of
its process.

A task runs in a directory of its own inside the job's directory, named after
its stage and its tool, such as `shower-pythia`, and keeps its record and its
files there. The command of each tool runs its task: `generate madgraph` runs
MadGraph, `shower pythia` runs Pythia 8 on the generated events through
`DelphesPythia8`, keeping the generator record of every showered event and
simulating nothing, and `simulate delphes` runs the detector card on that
record through `DelphesROOT`. A job may stop after the shower when only the
showered events are wanted. A stage without a tool, such as `omphjc shower`,
lists its tools.

A job command runs in the project that `--project NAME` names, or in the one
that holds the directory that `--project-dir` names. Without either, it runs in
the project that the environment variable `OMPHJC_PROJECT` names, then in the
project that holds the current directory, found from any directory inside it as
git finds a repository, and last in the active project. The active project is
used only by a command typed at a terminal, so that a batch job never runs in a
project switched to after it was submitted. Each job command first prints its
project.

```
omphjc generate madgraph HToBB --job-id 1 --events 1000 --project dev  # the registered project dev
cd runs/dev/HToBB && omphjc shower pythia HToBB --job-id 1             # the project above the current directory
omphjc generate madgraph HToBB --job-id 1 --events 1000 --project-dir runs/dev
omphjc generate madgraph HToBB --job-id 1 --events 1000 --project-dir runs/dev --cores 8 --timeout 7200
omphjc shower pythia HToBB --job-id 1 --project-dir runs/dev
omphjc shower pythia HToBB --job-id 1 --project-dir runs/dev --set Main:timesAllowErrors=100
omphjc shower pythia HToBB --job-id 1 --project-dir runs/dev --force    # run it again
omphjc shower pythia HToBB --job-id 1 --project-dir runs/dev --accept-input  # keep it after its events changed
omphjc simulate delphes HToBB --job-id 1 --project-dir runs/dev
omphjc simulate delphes HToBB --job-id 1 --project-dir runs/dev --card my_detector.tcl --force
omphjc generate madgraph HToBB --job-id 1 --events 5000 --project-dir runs/dev --tag large  # a second generation, beside the first
omphjc shower pythia HToBB --job-id 1 --project-dir runs/dev --tag large --upstream generate-madgraph-large  # its shower
omphjc simulate delphes HToBB --job-id 1 --project-dir runs/dev --tag large --upstream shower-pythia-large  # its simulation
omphjc clean HToBB --job-id 1 --project-dir runs/dev --set-aside  # drop what reruns set aside
```

```
runs/dev/HToBB/job_1/
├── job.json               the process, the job number and the seed
├── generate-madgraph/     the MadGraph working directory, MadGraph's own layout inside
│   ├── task.json          the record: what the task ran with and what came out
│   ├── logs/<run_id>.log  one log per run of the task: MadGraph's output
│   ├── logs/<run_id>.heartbeat  touched while the run works, removed at its end
│   ├── omphjc-lock        locked while a run or omphjc clean changes the task
│   ├── process/Cards/     the cards MadGraph ran with, hashed in the record
│   └── process/Events/run_01/unweighted_events.lhe.gz
├── shower-pythia/         the DelphesPythia8 working directory
│   ├── task.json
│   ├── logs/<run_id>.log  DelphesPythia8's output, Pythia's statistics included
│   ├── pythia.cmnd        the Pythia settings as run, hashed in the record
│   ├── particles_card.tcl the card that writes the record and simulates nothing, hashed
│   └── particles.root     every showered event's generator record (Particle branch)
└── simulate-delphes/      the DelphesROOT working directory
    ├── task.json
    ├── logs/<run_id>.log  DelphesROOT's output
    ├── delphes_card.tcl   the detector card as run, seeded, hashed in the record
    └── delphes.root
```

Every program of a job runs with the seed in its `job.json` (see
[Seeds](#seeds)), so running a job again gives the same events;
[What a rerun reproduces](docs/reproducibility.md) lists what else
they depend on, such as the core count for a process with MadSpin. The first
task that runs writes the process, the job number and the seed to `job.json`,
and no task runs in a directory whose `job.json` gives another process or job
number. `--tag TAG` runs a task of its own beside
the one without a tag, with its own directory, record and settings: the
directory has the tag in its name, such as `generate-madgraph-large`, and
both results are kept. A tag is written as a project name is, in lowercase
letters, digits, `_` and `-`, so that it names one directory on every
operating system. A file that a task reads from outside the
project, such as a card given with `--card`, is copied into
`inputs/<input name>/` of the task's directory when the task runs, so that
the project keeps what its jobs read and can be moved or cloned;
`--link-inputs` links the file there instead, for one too large to copy.

A task reads the events of a task of the stage before it. While the job has
one such task, it is read without being named. When the job has several, as
after `--tag`, `--upstream TASK` names the one to read by the name of its
directory, and `--upstream INPUT=TASK` names it for one input of a task that
has several. The record keeps the name of the task that was read, so the
same command needs no `--upstream` the next time, and the report shows it in
a row named after the input, such as `events from`. A finished task that is
asked to read another task keeps its result when that task holds the same
events; when it holds other events the command is refused, with
`--accept-input` to keep the result and `--force` to run again on those
events, and with a tag of its own a new task runs beside the first.
Each task keeps a record, `task.json`, in its
directory: its job, by process and job number, its stage and tool, its run
options, such as the time limit, the parameters that fix what it makes, with
the given ones apart from those derived from its inputs, the events it read,
its result, and one entry per run with the run's ID, its status, its start
and end times, the host it ran on, the version of omphjc, the software that
the run used (the file of each program that it started, the versions that
each installation states, and the optional software that it did not find),
the interval of its heartbeat, and what it took: the wall time of the run and
the CPU time and peak memory of the program's processes.
The path given with `--mg5`, `--delphes-pythia8` or `--delphes-root` is not a
run option: it holds for the command that gives it, and a later command takes
the program from PATH unless it gives the option again. A finished task
whose program would now run another version of MadGraph, Pythia 8 or Delphes
than the run that made it is kept with one warning that names each version
that changed; `--force` runs it again. The run ID is the
start time in UTC and eight random hexadecimal digits, such as
`20261027T153012Z-4f9c2a1e`, and the task's report prints it first. Each run
writes the log of its programs to `logs/<run_id>.log` in the task's
directory, where it stays when the task runs again, so a failed or
interrupted run keeps its log too. While a run does its work, it touches its
heartbeat file, `logs/<run_id>.heartbeat`, every 30 minutes, and removes it
once the end of the run is recorded; the next run removes the files of runs
that were killed. A task that starts over, under `--force` or with other
parameters, removes the logs and the heartbeat files of the runs it no longer
lists. The status of the task is that of its latest run, and what a rerun followed is
the status of the run before it: a failure, an interruption, or, after a run
that was done, a missing output.
The result names the task's outputs, giving each file's size and an event
file's format, number of events and fingerprint. Two event files with the same
events have the same fingerprint
([Same events, different files](docs/reproducibility.md#same-events-different-files)).
The outputs include the cards that steered the task's program, as the run
used them. The fingerprint of a card is that of its settings as the program
reads them, so that comments and layout do not count. The result holds the
metadata of what the task made as well.

| Task | Parameters | Input | Cards | Metadata |
|---|---|---|---|---|
| `generate-madgraph` | event count, process definition, run card, MadSpin choice | the model folder and the MadSpin card, for a process that has them | process card, run card, parameter card | event count, matched jet limit, MadGraph version, cross section with its error, cores MadGraph ran on |
| `shower-pythia` | Pythia settings | the generated events | Pythia command file, record-only Delphes card | Pythia version, events read, fraction kept when the matching is on |
| `simulate-delphes` | none | the showered events, the detector card | detector card with the seed | none; the number of events is counted in `delphes.root` |

In Python, `spec.madgraph.process` groups the model, ordered definitions
and process expressions in one `MadGraphProcess`. The enclosing
`MadGraphConfig` holds the run card, input paths and MadSpin choice.
Pass the definition as the `process` argument to `MadGraphGeneration`.
The catalogue, Python constructor and task record use the same three
names, `model`, `define` and `generate`.
Supplying a process replaces the entire definition. The constructor always
produces a task with a process, a run-card mapping and a MadSpin choice.
A sample without a `madgraph` block needs an explicit `process`. Its run
card starts empty and MadSpin defaults to off.

The task selects the model search directory and the MadSpin card when it
is made. Set `uses_madspin=False` to disable decays, or use
`uses_madspin=True` and supply a card through `input_paths` if the catalogue
has none. Delphes selects its detector card the same way. File checks
and fingerprints wait until preparation. Reopening a task restores these
choices even if the catalogue defaults have changed. A generation with MadSpin disabled
refuses an explicitly supplied MadSpin card at construction.

`input_defaults["models_dir"]` names the directory to search for the chosen
model. To select a particular folder, use `input_paths={"model": folder}`.
A saved default location inside the project uses a relative path with
forward slashes. External locations retain their absolute paths.

Pass just the settings to change in `run_card` or in the `settings` of a
shower. Each task starts with the shared and sample defaults and merges the
supplied values by name, spelled as in the catalogue. Nested mappings merge
recursively, so a cut for one PDG code leaves the other cuts in place. To
supply the whole mapping, wrap it in `Replace` from `omphjc.schema`. A
supplied value can correct an invalid default. Any remaining invalid value
names its source.

| Argument | Settings the task uses |
|---|---|
| `run_card={}` or omitted | All catalogue defaults |
| `run_card={"ptj": 20}` | Catalogue defaults with `ptj` set to 20 |
| `run_card={"pt_min_pdg": {25: 80}}` | Change the cut for particle 25 and keep the others |
| `run_card={"pt_min_pdg": Replace({25: 80})}` | Keep only particle 25 in `pt_min_pdg`, preserving the rest of the run card |
| `run_card={"pt_min_pdg": Replace({})}` | Clear `pt_min_pdg` and keep the rest of the run card |
| `run_card=Replace({"ptj": 20})` | Just `ptj` set to 20 |
| `run_card=Replace({})` | No run-card settings from the catalogue |

The same rule applies to the `settings` of `PythiaShower`. A whole-field
`Replace` skips `pythia.settings`. Run controls still come from the task, and
a shower of matched events still adds the matching settings that you leave
out.

```python
from omphjc.schema import Replace
from omphjc.tasks import MadGraphGeneration, PythiaShower
from omphjc.tools.madgraph.config import MadGraphProcess

process = MadGraphProcess(
    model="heft",
    define=("p = g u c d s u~ c~ d~ s~ b b~",),
    generate=("p p > ve ve~ h, h > b b~",),
)
task = MadGraphGeneration(job, n_events=1000, process=process, run_card={"ptj": 20})
minimal = MadGraphGeneration(job, n_events=1000, run_card=Replace({"ptj": 20}))
shower = PythiaShower(job, settings={"Tune:pp": 14})
```

`shower.settings` holds the settings that the shower was given: those of the
catalogue, changed by the ones you pass. `shower.prepare()` finds the
generation and, for matched events, adds the settings that were not given:
the matching defaults of the catalogue and the values that follow from the
generation, such as `JetMatching:qCut`. The added settings are *derived*, and
the others are *given*. `run` prepares the shower itself.

```python
shower.prepare()
shower.settings["JetMatching:qCut"]   # 45.0, from xqcut = 30
shower.settings.given                 # the catalogue's settings and yours
shower.settings.derived               # the settings that were added
```

The command file, the task record and the comparison with a previous result
all use the complete settings. `shower.parameters` is available once the
shower is prepared. If the preparation fails, the shower keeps the settings
it was given and no derived ones. A disabled veto warns once after the run
passes its checks. If a warning filter raises an exception, the previous
record and events stay intact.

After `prepare()`, `shower.inputs["events"]` gives the event file, and
`shower.input_sources["events"]` gives the task that made it, with its
record. For example, to see a setting of the generation and the cross
section that its run recorded:

```python
shower.prepare()
source = shower.input_sources["events"]
print(source.task.run_card["ptj"])
print(source.record.metadata["cross_section_pb"])
```

Both are as `prepare()` found them. Call it again after a later run of the
generation.

A derived setting is worked out again each time the shower is prepared, and a
given one keeps its value. If the generation changes `xqcut` from 30 to 60, a
derived `JetMatching:qCut` changes from 45 to 90, and a shower made with
`settings={"JetMatching:qCut": 45}` stays at 45. To change one setting of a
prepared shower and keep the others derived, use `|`:

| `settings` in `dataclasses.replace(shower, settings=...)` | Given settings | Settings added when prepared |
|---|---|---|
| `{"Tune:pp": 5}` | The catalogue's, with `Tune:pp` set to 5 | All matching settings |
| `shower.settings \| {"Tune:pp": 5}` | Those of `shower`, with `Tune:pp` set to 5 | The ones derived in `shower` |
| `{**shower.settings, "Tune:pp": 5}` | Every setting of `shower`, at its present value | None |

The settings of a task are read-only. `|` returns new ones and merges as the
constructor does, so `generation.run_card | {"pt_min_pdg": {25: 80}}` changes
the cut for particle 25 and keeps the others.

Spell a name as `shower.settings` does. With another spelling, `|` holds both
names, and the shower refuses two names that differ only in case:
`shower.settings | {"jetmatching:qcut": 50}` is an error. In the same way,
write a particle code as the integer `25` and not as `"25"`.

In Python, `Replace` acts only at the level where you use it. A whole-field
replacement skips the default factory. All supplied values still undergo
validation. Copying a task with `dataclasses.replace(task, tag="copy")`
preserves its settings. Supplying a new plain mapping to that call updates
the catalogue defaults, as it does in the constructor.

The task writes the complete mappings to `task.json`, under
`parameters.given` and `parameters.derived`:

```json
"parameters": {
  "given": {
    "settings": {"Beams:frameType": 4, "Tune:pp": 14}
  },
  "derived": {
    "settings": {"JetMatching:merge": true, "JetMatching:qCut": 45.0}
  }
}
```

A class of task adds its derived entries with `Task.derive_parameters`, and a
task that derives nothing has an empty `derived`. An entry is in one of the
two parts, and a record with the same entry in both is refused. For task
records from before schema 18, move old job directories aside and run the
tasks again. Both MadGraph layouts produce the same nested
`parameters.given.process` with `model`, `define` and `generate`. Reopening
the task requires that complete object and restores the saved values without
adding defaults from the catalogue.
Values are compared as JSON tells them apart, so `true` and `1` are two values
while `20` and `20.0` are one.

Keep input files outside the paths the task clears. For example, to reuse
a model from a previous run, copy it out of the task's `models/` directory
before passing it in `input_paths`. A task refuses an overlapping input
before changing its record or removing files, even with `--force`. This
includes earlier logs and heartbeat files scheduled for removal. Every
link on the way to the file must also survive cleanup. For example, use
the original path to an external card instead of a link in the previous
run's `inputs/` directory.

Apart from its parameters, the record holds each input under `inputs`, by the
name of the input: the task that made its events, or no task for a file that
the task was given by its path, such as the detector card or the MadSpin
card, and, as for an output, where the task read the file, its size and its
fingerprint. A file in the project is recorded by its path within the
project, and a file from outside it by its copy in the task's directory, so
a project can be moved. A card is fingerprinted by its settings as its program
reads them, so a card that differs only in comments and layout keeps the
task's result, and a model folder by its files, leaving out hidden files and
the caches that an import of the model writes there. A task run again with
the same events therefore keeps the tasks that read it, and a task whose
input changed is refused unless `--force` is given. `--accept-input`, which
every task command takes, keeps the result of such a task without running it,
when nothing but its inputs differ; a task that has not finished
runs as it does without the option. The record then keeps the fingerprint of
the file the task ran on and adds an entry under `accepted` with the
fingerprint it was accepted for and the time, and the task's report shows
both in a row named after the input, such as `input events`. The tasks that
read it stay as they are, since its output has not changed, and a further run
of the task drops the acceptance.

A task is out of date when one of its inputs changed after it ran and the
change was not accepted: the task it read made new events, or a file given
by its path, such as the model folder, was edited. A task refuses to read one
that is out of date. The check goes up the chain through the
records, so `omphjc simulate delphes` after `omphjc generate madgraph` made
new events names `omphjc shower pythia` as the command to run first, with
`--accept-input` to keep its result or `--force` to replace it. A missing
file, such as events deleted after the task that read them finished, makes no
task out of date.

`omphjc status` lists the tasks of the specified jobs that need attention,
before anything runs: a task that has not run, failed, was interrupted or is
still running, one whose output is missing or has another size than recorded
(`missing output`, `changed`), one whose input changed after it ran (`stale`),
and one that reads a task in any of these states (`upstream stale`). A run
whose process was killed or whose node failed stays recorded as running, so a
running task whose heartbeat file has not been touched for two hours, or for
four of its heartbeat intervals where that is longer, is `lost`;
`--lost-after SECONDS` sets another limit, and the task's command runs it
again. A task kept with `--accept-input` is `accepted`. Each status is
judged from the records of the job, the sizes of the outputs and the heartbeat
files, so the command opens no event file and runs no program. `NAME` lists
one process and `--job-id` one job of it, `--all` lists the done and accepted
tasks too, and the jobs that have not started are listed as ranges. Each job
is listed as soon as it has been judged, and a job or a process whose records
cannot be read is listed with its problem. The command exits with status 1
unless every task is done or accepted and every specified job has started, so
a batch script can test it. A task that never ran in a job where others did is
listed only when a task reads it, so status 0 says that what ran is in order.
```
omphjc status --project dev                      # every process of the project dev
omphjc status HToBB --project dev                # the tasks of HToBB that need attention
omphjc status HToBB --job-id 17 --all --project dev  # every task of job 17
```

Running a task again keeps a result recorded as done whose outputs are
present and whose parameters and input events match, runs again a task that
failed, was interrupted or lost an output, replacing what it left, and refuses
other parameters or input events unless `--force` is given. Such a run with
the same parameters and input events is
added to the task's record, which marks a run left behind by a killed
process as interrupted, and the report then counts the runs; a run with other
parameters or input events, or with `--force`, starts a new record. The seed is
not one of the parameters, since every task of a job runs with the seed in the
job's `job.json`; a task that ran with another one is refused, also with
`--force`. A task with an output that no
longer has the size in the task's record, as after a truncated copy, is
refused, and so is the task that reads it, until it is run again with
`--force`. A job that receives `SIGTERM`, as from a batch system's time limit,
or is stopped with Ctrl-C stops its program and records the run as
interrupted before it exits; a failed run is one whose program or omphjc
failed. A task runs in one process at a time: a run holds a lock of the
operating system on `omphjc-lock` in the task's directory, and a second
command for a running task is refused at once, `--force` included, with the
latest run that the task's record shows. The system releases the lock when
its process ends, however it ends, so a job requeued after a kill runs.
Whether the lock keeps out a process on another node depends on the file
system; where it does not, the earlier run reports at its end that it was
replaced and leaves the record of the newer run in place. On a file system
without locks the run is refused with the system's reason, and `--no-lock`
runs it without the lock. A rerun deletes only what it can recognise as the
earlier run's: anything else in the earlier run's place, as after a hard kill
or a change made to the files since, is moved into `omphjc-set-aside/` in the
task's directory instead and stays there. A file that another program writes
into one of the run's folders counts as a change too, such as the `.DS_Store`
that the macOS Finder writes into a folder it opens. On Windows a rerun cannot see changes, so it
sets aside everything the earlier run left. The task's report counts those
folders, the task's record names the folder its run made, and
`omphjc clean --set-aside` deletes them, holding the lock of each task that
it cleans (`--dry-run` lists them with their sizes first).
MadGraph's directory and the showered events are kept after the simulation.

## Acknowledgements

The process definitions, cards and Delphes configuration follow the JetClass
production by the jet-universe project (MIT),
[jet-universe/jetclass_generation](https://github.com/jet-universe/jetclass_generation);
`config/PROVENANCE.md` records the exact files taken from it.
`config/references/delphes/delphes_card_CMS.tcl` is part of
[Delphes](https://github.com/delphes/delphes) and keeps its license, the GNU
GPL version 3 or later (`LICENSE` and `COPYING` beside it).
The vendored `heft` model is the MadGraph5_aMC@NLO Higgs effective-field-theory
model.

## License

MIT. See `LICENSE`.
