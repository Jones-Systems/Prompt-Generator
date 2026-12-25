# Hardening status: PAUSED

Group `prompt-generator`, task `cloud-a5f3026b`. Paused 2026-12-25 on the owner's instruction, before any pull request
was opened. **The code on this branch is unfinished: it is tested, but its independent review was stopped before it
reached a verdict. Do not merge it as it is.**

This repository is public, so items that do not belong in a public branch are not mentioned here. They were reported
to the owner directly.

## Second pause (2026-12-25)

Work resumed for a few minutes and was paused again on the owner's instruction. Where this section and the rest of the
file differ, this section is right. `main` was still `2d4b9f2`, with no open pull requests.

Changed since the first pause, each with a test; 114 tests passed with warnings as errors before this pause:
- R2-1 is fixed: `validate_catalog` now checks the copy it returns. The new test fails with the old order.
- `import --plan` replaces only an empty file or an earlier plan, no longer the report of a finished import.
- The publication test now requires a top-level `permissions:` block in every workflow, refuses every form of the
  `secrets` context, and accepts container images pinned by digest.

Open questions now answered: a null `required_participants` is still refused, as on `main`; the only caller of
`_payload_from_template` validates its result; the public schema has always required `delivery`.

Checked: 6,000 random catalogs gave the same accept or reject decision, digest and lookups on `main` and with the contract
changes. Only the error text for a malformed catalog alias differs, because that check now runs first.

Half done: all nine sub-agents had restarted on the tasks listed below and were stopped after about two minutes. None
had updated its report, so there is no new finding and still no review verdict. The mutation run had started again from
zero and reached 151 results, not yet looked at. The three planned branches were rebuilt from `main` with these changes,
locally only; the commits on this branch hold the same content.

Next steps are unchanged, except that step 3 now covers only the questions still open.

## Where things stand

| Step | State |
|---|---|
| Sweep 1: nine areas, whole repository | Done |
| Each important finding checked by a different sub-agent | Done |
| Fixes and tests | Done for the items listed below |
| Independent correctness review and security/privacy review (`AGENTS.md`) | **Stopped after reading; no verdict** |
| Reachable-history scan before publication (`AGENTS.md`) | **Not started** |
| Sweep 2 | **Stopped almost at once; no confirmed finding except R2-1** |
| Pull requests | None opened |

Base is `main` at `2d4b9f2`. This branch adds three commits, one per planned pull request. They were built so that each
one can become its own branch from `main`. Only `README.md` is changed by two of them, in different sections.

| Commit subject | Planned branch | Files |
|---|---|---|
| Unfinished: import, generate, dispatch and recovery command fixes | `cloud/harden-20261225-prompt-generator-commands` | `cli.py`, `generation.py`, `integrity.py`, `migration.py`, README, `docs/migration.md`, three test files |
| Unfinished: contract, catalog, ledger, coordination and mode fixes | `cloud/harden-20261225-prompt-generator-contracts` | `contracts.py`, `catalog.py`, `identity.py`, `dispatch.py`, `reviews.py`, `coordination.py`, `modes.py`, one example, four test files |
| Unfinished: CI smoke test, publication tests and packaging fixes | `cloud/harden-20261225-prompt-generator-ci` | `ci.yml`, `.gitignore`, `pyproject.toml`, `py.typed`, README "Development", check groups, publication tests, three document corrections |

Test results on this branch: 114 tests pass with warnings as errors (`main` has 56). Command:
`PYTHONPATH=src python3 -m unittest discover -s tests`. The three planned branches merged without conflict in all six
orders and gave the same tree each time.

## Fixed on this branch

Line numbers are for `main`. Every behaviour fix in the source code has a test that fails on `main`'s source. The pure speed
changes have none, apart from two that count validations.

### Commands
| ID | Severity | Where | What went wrong |
|---|---|---|---|
| M1 | high | `migration.py:190` | A source directory that cannot be read was skipped, and the import still reported `ok` and `verified`. |
| CLI-1 | high | `cli.py:600-607` | `import --dry-run --plan P` replaced an existing destination file, or its own provenance input, with the plan. |
| M2 | medium | `migration.py:206-221`, `285-290` | A destination or target inside the source wrote into the source; each re-run nested another copy. |
| M3 | medium | `migration.py:261` | JSON without a `prompt_id` but with `"revision": 0` gave a plan that apply then refused. |
| M5 | low | `migration.py:244`, `398-404` | Two imports into one destination could fail on each other's short-lived second link. |
| M7 | medium | `docs/migration.md`, README | Wrong statements on colliding files, atomic replacement, malformed JSON, exit codes and `dispatchable=false`; nothing on leftover locks or temporary files. (documents) |
| GEN-1 | medium | `generation.py:301-309` | A full disk or Ctrl-C while taking the lock left the lock file, so every later `generate` failed. |
| Lock release | low | `generation.py:311-318`, `cli.py:98-104` | Releasing a lock removed whatever had that name, even a lock someone else had taken after a manual cleanup. |
| GEN-2, GEN-6, G-3 | medium | `generation.py:563-599` | `recovery` did not mention a leftover lock, a leftover pointer file or a `CURRENT` naming a missing generation, and gave no report when `CURRENT` was hard-linked. |
| GEN-3 | medium | `generation.py:143-144` | A prompt that mentions a begin or end marker stopped `generate` for the whole catalog. |
| GEN-4 | medium, speed | `generation.py:397`, `414`, `431`, `646-652` | Each prompt was validated 19 to 30 times and rendered 3 to 5 times in one `generate`. |
| XG-1 | low | `generation.py:627`, `658-661` | `check` accepted `true` in place of `1` in the manifest or index. |
| GEN-8 | low | `generation.py:334-345` | Two first runs at the same moment could fail with a raw `File exists`. |
| PI-2, PI-3 | low | `integrity.py:170`, `175` | A finished write was reported as failed when the directory cannot be opened for reading; Ctrl-C left a temporary file. |
| CLI-2 | medium | `cli.py:73-104`, `557-576` | `dispatch check` took the write lock and created missing directories. |
| CLI-3 | medium | `cli.py:147-148` | A short write to standard output lost the rest of the result and still exited 0. |
| CLI-4 | medium | `cli.py:473-474`, `600`, `609` | `check --catalog ""` and `import --plan ""` skipped the check that was asked for. |
| CLI-5, CLI-6, CLI-10 | low | `cli.py:432-436`, `461`, `286-326` | Catalogs were validated again after loading (no separate test); a failed `generate` still created its output root; `validate` accepted migration reports the public schema rejects. |

### Contracts and library
| ID | Severity | Where | What went wrong |
|---|---|---|---|
| LG-1 | medium | `dispatch.py:500-504` | The lineage guard worked in one recording order only. |
| LG-2, LG-3, LG-5 | medium | `coordination.py:93`, `161-163`, `313-320` | A failed gate that is not listed as required was ignored; an explicit `sibling` ignored overlapping paths; the class and the mapping had different defaults for `required_participants`. |
| LG-8 | low-medium | `dispatch.py:249-252`, `reviews.py:206-209` | A digest that contradicts its own payload or source was accepted. |
| LG-6, 12, 14, 17 | low | `reviews.py:253`, `97`; `coordination.py:172`; `dispatch.py:109` | Wrong status reason; records kept a caller's list; the error class depended on a gate's name; `"c "` and `"c"` counted as different carriers. |
| M2, M3, M5, M6, M7, M10 (modes) | medium to low | `modes.py:162-168`, `198`, `219-247`, `341-343`, `568-580`, `632-640` | Optional fields were not checked; `HEAD`, `refs/heads/main` and names Git rejects passed as task branches; an initial binding could name its own handle as the previous one; text around a carrier was dropped silently; raw errors for wrong types. |
| M11, CTD-4 | low | `examples/coordination/sibling.json` | The example failed its own check, and no test loaded it. |
| C4 | medium | `contracts.py:223-231` | The public validators did not check catalog alias values. |
| C8, IC-1 to IC-3 | speed, low | `contracts.py:172`, `catalog.py` | Repeated validation of each prompt; a scan of all prompts per lookup; a rejected `add` left aliases behind. |
| IC-4, IC-10 | low | `identity.py:140-175`, `230`, `260-271` | The registry reader accepted wrong versions and shapes. **Not checked by a second sub-agent.** |

### CI, tests and packaging
| ID | Severity | Where | What went wrong |
|---|---|---|---|
| CTD-2 | medium | `ci.yml:52` | The nightly smoke test passed on a wheel without templates. |
| CTD-3 | medium | `tests/test_publication_safety.py:10-47` | The publication tests read 31 of 59 tracked files and one workflow. |
| CTD-1, M1 (modes), C7 | medium | several test files | Tests did not cover the promise in their name; 71 of 79 mode guards could be switched off unnoticed (now 51 of 80). |
| CTD-5 to CTD-10 | low | see the commit | No `.gitignore`, job timeout or `py.typed`; no test instructions; unmapped source files; outdated notes. |

Speed, CPU seconds for 500 prompts, three runs each, output trees byte-identical. These were measured on the full set of
fixes, which is slightly larger than this branch:

| | first `generate` | same again | changed catalog | `check` |
|---|---|---|---|---|
| `main` | 2.8 to 3.4 | 4.4 to 7.8 | 5.8 to 6.4 | 1.9 to 2.4 |
| all fixes | 1.0 to 1.5 | 0.9 to 1.2 | 1.9 to 2.1 | 0.8 to 1.1 |

Compatibility evidence: 8,000 random catalogs gave the same decisions and bytes before and after the catalog change
(before the last merge); 8,000 ledgers written by `main` reloaded to identical bytes.

## Half done

- **R2-1, low, introduced by the IC-1 change:** `validate_catalog` checks the caller's document but returns a copy that was
  not checked, so an in-process caller with unusual key types can get an invalid document back. JSON input and the
  command line cannot reach it. Seen on the prototype, not re-run here. Tried fix: copy first, then validate the copy.
- **Reviews:** all four reviewers had read most of the diffs and run nothing. Their open questions, none confirmed:
  - Does an explicit `"required_participants": null` now mean "everyone" where `main` refused it?
  - After a correction is recorded, every later revision of the original is refused on that carrier. Is that wanted?
  - Are three coordination changes (LG-2, LG-3, LG-5) bug fixes or policy? No document defines them.
  - Do all callers of `modes._payload_from_template` still parse and validate its result?
  - Does the nested prompt schema refuse everything the separate per-prompt call refused?
  - Can `release_lock_file` hide the original error if the file system reports something other than "not found"?
  - `--plan` can replace a saved apply report, because it has the same `kind` as a plan.
  - The new workflow test does not require a `permissions:` block to be present.
  - Can stored registries lack `delivery`, which is now required?

## What each sub-agent was doing

All nine reported effort `xhigh` in sweep 1. All are stopped.

| Sweep 1 area | Round 2 task | State at the pause |
|---|---|---|
| Modes, templates, examples | Correctness review of the commands commit | Diff read, nothing run |
| Paths and integrity | Correctness review of the contracts commit | Diff read, nothing run |
| Dispatch, reviews, coordination | Security/privacy review of commands and CI; correctness of CI | Diffs partly read, nothing run |
| Command line | Security/privacy review of contracts; odd-input sweep of all commands | Diff read, sweep not started |
| Generation | Interruption and concurrency across commands | 119 tests run once on the full tree; no fault injected |
| Contracts and schemas | Emitted documents against the public schemas | Reading only |
| Identity and catalog | Guards that no test notices | 118 of 1,128 mutants run: 30 noticed, 88 not, only `catalog.py` and part of `cli.py` reached. No test written |
| CI, packaging, tests, docs | Follow every documented step with the installed wheel | Cut off by a usage limit just after building; no report |
| Import | Import at scale and with odd file trees | 119 tests run once on the full tree; nothing measured |

Untested guards that protect a documented rule, from the partial mutation run: duplicate prompt revision, alias collision
and alias to an unknown prompt in `validate_catalog`; positive revision in `lookup`; both `search` filters; the
regular-file and output-parent checks in `cli.py`; version and digest checks on generation metadata.

## Confirmed, not fixed

Owner decisions:
- `reviews.py:243-252` and `:102`: one reviewer's pass hides another's rejection of the same bytes, and a reviewer cannot
  review the same revision again.
- `dispatch.py:503`: revision 2 of a prompt with lineage is always denied on a carrier that got revision 1.
- `generation.py:498-500`: if the snapshot behind `CURRENT` is damaged or from an older generator, nothing can be published.
  Any stricter catalog rule has the same effect on existing output roots.
- `schemas/catalog.schema.json:13`: `$ref` names the prompt schema by file name, but its `$id` differs. Correcting it helps
  loaders that use `$id`, breaks loaders that use file names, and changes the digest of a file named v1.
- `contracts.py:252-253`: impossible timestamps are accepted. Refusing them could strand an existing output root.
- `migration.py:249-263`, `300-306`: any file starting with `{` must be strict JSON, so templates such as `{{role}}` stop an
  import; the duplicate check ignores `kind`.
- `migration.py:465`: imported files always get mode 0600.
- `catalog.py:174-182`: IDs that differ only by case; an alias may equal another prompt's local ID.
- `modes.py`: a Level 3 resume contract cannot be rendered; type of `recovery.attempt`; branch equal to base.
- Locks that clear themselves after a kill; a `dispatchable=false` field in generated files.
- The `test` check is required by policy only; `main` has no branch protection or ruleset.

Real, low value: `integrity.py:154` (`replace=False` race), `paths.py:47-57` (names over 255 bytes), `modes.py:52` and
`:617-629`, `reviews.py:182-203`, `dispatch.py:431-433` (quadratic bulk append), `coordination.py:212`, `269-280`,
`migration.py:357-372` (whole source in memory), `generation.py:332-345` (library reads create directories),
`generation.py:178-215` (other error types), `catalog.py:233-244` (search ignores catalog aliases and Unicode forms),
`cli.py:513-539` (conflicting arguments ignored), `contracts.py:536` (`scopes="read"`), tests in the source archive.

## Next steps

1. Wait for the owner to say resume.
2. Add back the items held out of this branch, if the owner agrees to publish those fixes.
3. Apply R2-1 with a test, and answer the open review questions above.
4. Finish the independent correctness and security/privacy reviews, and scan the reachable history of each branch.
5. Finish sweep 2: interruption, schema drift, mutation run, documentation walk-through, import at scale, odd input.
   Stop after two empty sweeps in a row, or five in total.
6. Split this branch into the three planned branches from current `main`, without this file. Test each as root and without
   root's capabilities, and in every merge order. Then push once and open at most three pull requests.

Not covered so far: macOS, Windows, network and case-insensitive file systems, real power loss, Python other than 3.13,
and consumers outside this repository.
