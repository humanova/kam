# Source manifests (kam-source/1)

One YAML file per source copy. Each says what the copy is, and records three dates separately:
- **composed:** when the work was composed;
- **copied:** when the witness the edition transcribes (manuscript, print, register) was made;
- **published:** when the edition came out.

Each date says what it rests on (`basis`) and where it is stated (`stated_in`). Zones mark which pages or records are
the text, and which are the editor's prose, an index or apparatus.

The schema and the checks are in `kamcorpus/manifest.py`; read its docstring.

**Why.** Every date error in the findings round came from the wrong layer. Şevket, for example, was dated by the
work's composition (1310), but the text read was a lithograph of about 1900. A manifest lets the tools compare
findings on the **safe date**, which is the copy's.

**What the tools do with a manifest:**
- **`kam timeline`:**
  - ranks a covered record on its safe date;
  - shows all three layers and any flags;
  - sets aside hits in non-text zones.
- **`kam quote`:**
  - the evidence's tier comes from the zone (an introduction is `scholarship`, not `primary`);
  - its reading type comes from `copy.text.kind`;
  - its date is the safe date, with the layers attached.
- **`kam check`:** a claim on a covered record must name its date layer (`date.layer: composed|copied|published`).
  - **Later copy:** a claim dated by the composition, when the copy is more than 25 years later or undated, must
    carry `date.caveat: later_copy` ("composition-dated, later copy").
  - **Modernised:** a modernised or abridged recension can't be dated by the composition.
- **`kam manifest check`:**
  - schema and allowed values;
  - date order;
  - Hijri/CE agreement;
  - the allowlist (`ALLOWLIST.yaml`);
  - the sha256 of a workspace copy;
  - witnesses that two manifests date differently.

**Still needs a person:**
- that the edition really transcribes that witness;
- that a codex is not composite;
- that a colophon is the copyist's;
- the zone ranges.

**Kinds of manifest:**
- **base:** `applies_to: {corpus: base, work_ids: [...]}` describes works already in the corpus. Records outside its
  zones keep the old code paths unless `default_role` is set.
- **workspace:** `applies_to: {corpus: workspace}` sits in `$KAM_WORKSPACE/sources/` and is loaded by
  `kam source add`. Pages outside every zone are `unclassified`, and never count as attestations (fail closed).
- **reference:** `applies_to: {corpus: none}` describes an edition or witness we don't hold, such as Özkan's
  description of Yozgat 396. It takes part in the witness-conflict check.

The test is `tests/test_manifest_dates.py`. The four date errors of the findings round, and öbek's composition date,
must all flag from the manifests alone.
