# Moving a consumer tool to a new eedesigncore version

eedesignfootprints, eedesignsymbols and eedesignpanels each pin one exact eedesigncore
version, because eedesigncore writes every file they make and so decides their output. This
page says how a tool moves its pin with the least work that still proves the output.

## The rule

A pin move needs a rebuild and an output comparison only for the parts of the tool that ran
eedesigncore code which changed. Every other part moves with an install and an import.

`scripts/consumer_impact.py` decides this from the code, not from a judgement:

- `record` runs one target of the tool under `coverage`, with the pinned eedesigncore. A
  target is one generator, one command or one test run. The record lists each eedesigncore
  function, class and module body that ran, by name, and each eedesigncore data file that
  the target opened.
- `check` compares the old and the new eedesigncore tag scope by scope. Docstrings, comments
  and formatting do not count. An added import, an added constant and an added `__all__`
  name do not count; a removed or edited one does. `__version__` does not count. It reports,
  for each target, the changed scopes that the target ran, and any change to eedesigncore's
  own dependencies.

## The procedure

1. Keep a record of each target at the current pin, in the tool's repository:
   `eedesigncore_usage/<target>.json`. Record again after each pin move and after each
   change to the tool that can reach new eedesigncore code.
2. When eedesigncore releases, run `check --old <pinned tag> --new <new tag>` on the
   tool's records.
3. A target with no hits: no rebuild. Move the pin, install from the new tag in a clean
   environment, import, and run the dependency license test.
4. A target with hits: rebuild that target with the old and the new pin and compare the
   output byte for byte. Equal output moves the pin. A difference is read: an intended
   eedesigncore change (for example, KiCad parity) is recorded in the tool's CHANGELOG; any
   other difference is a defect, reported to eedesigncore.
5. Release the tool with the new pin, and record its targets again at the new pin.

## Evidence (2026-12-01)

The records of eedesignfootprints 0.2.0 (7 targets), eedesignsymbols 0.2.0 (9 targets) and
the eedesignpanels fast suite, made at eedesigncore 0.38.0, were checked against each
release step from 0.38.0 to 0.46.3:

| Step | Footprint targets hit | Symbol targets hit | Panels hit |
|---|---|---|---|
| 0.38.0 to 0.39.0 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.39.0 to 0.39.1 | 0 of 7 | 0 of 9 | 1 of 1 |
| 0.39.1 to 0.40.1 | 7 of 7 | 9 of 9 | 1 of 1 |
| 0.40.1 to 0.41.0 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.41.0 to 0.43.0 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.43.0 to 0.44.0 | 7 of 7 | 9 of 9 | 1 of 1 |
| 0.44.0 to 0.45.0 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.45.0 to 0.46.0 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.46.0 to 0.46.1 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.46.1 to 0.46.2 | 0 of 7 | 0 of 9 | 0 of 1 |
| 0.46.2 to 0.46.3 | 0 of 7 | 0 of 9 | 0 of 1 |

For the later steps the records were made at 0.38.0, not at each step's old version, so a
code path that only a later version reaches is not seen there.

The check found the one real behaviour change of that range: `load_mod` and `_dump_pad`
(0.40.1) changed how a KiCad 9 footprint is written, and the eedesignfootprints courtyard
test saw it. The full builds of the footprint and symbol libraries with 0.38.0 and 0.46.x
were byte-identical, so the 0.40.1 and 0.44.0 hits on the generators were changes in code
they run that did not change their output for the shipped data. The check gives such hits
by design: it says where output can change, and the comparison says whether it did.

For eedesignpanels the check hit the 0.44.0 step in `pcb/transform.py`, where the pad angle
of a turned footprint became normalised as KiCad does. The eedesignpanels tests that fenced
the old behaviour failed there, as intended, and panels of four real KiCad 10 boards were
byte-identical with 0.38.0 and 0.46.3.

## What it cannot see

- Code reached only through a subprocess. A target that starts Python again is recorded
  only in its own process.
- Behaviour that depends on a dependency of eedesigncore. `check` reports each changed
  dependency line; treat it as a hit on every target.
- A path that the recorded run did not take. The record is as complete as the target's run:
  a full build and the full test suite.
