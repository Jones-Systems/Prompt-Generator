# Source-preserving migration

`prompt-generator import` and its `migrate` alias copy inert source bytes into
a destination after a deterministic dry-run. The source is never edited or
deleted, and imported prompt text is never executed or interpreted as a
template.

## Plan and apply

```text
prompt-generator import ./source ./destination --dry-run --plan migration.json
prompt-generator import ./source ./destination --apply --plan migration.json
```

The dry-run report includes every source and target path, byte count, SHA-256
source digest, detected prompt identity/revision when present, collision/error
status, and optional provenance. The report itself is canonical JSON. Applying
recomputes the plan and, when `--plan` is supplied, requires byte-for-byte
equality with the saved plan before writing. Each new target is prepared in
the destination directory, verified by digest, and published without replacing
an existing name. Publication uses a hard link or an exclusive rename when
supported. Otherwise it copies from a private staging directory into a newly
claimed file. This last method can expose the file before the copy completes.
An existing different target is a collision and is never overwritten; an
existing equal target is idempotently unchanged. One
collision or error stops the whole apply before anything is written.

`--dry-run --plan` writes only to a new path, an empty file, or an earlier
migration plan. A saved plan is valid only while the source and destination
are unchanged and the same `--provenance` is supplied: after a complete or
partial apply, make a new dry-run or apply without `--plan`.

The plan digest identifies the exact report bytes. It is an integrity aid, not
a signature or authorization. Provenance fields record caller-supplied source
metadata and do not grant a license. Real campaign imports remain outside the
public MVP until ownership, licensing, privacy, and provenance are separately
settled.

## Failure and recovery

Unreadable source directories, a destination or target inside a source
directory, symlink components, hard-linked targets, a prompt identity and
revision repeated within the source, and target changes after planning fail
closed. Source content that starts with `{` but is not strict JSON also fails
closed; any other content is copied as is, without identity detection. `..` in
the two path arguments is normalized before these checks.

Sources and already-valid destination files remain available for inspection.
The migration command has no cleanup mode. An interrupted apply can leave a
`.migration-*` temporary beside its target: confirm that no apply is running,
delete it, and run the import again. Generation remnants are inspected
separately with `prompt-generator recovery ROOT --dry-run`, which only reports
classification and never deletes unreachable entries.
