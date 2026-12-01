# Tasks: agent_voice-agent

<!-- plan-builder:scaffold — replace every <placeholder>, then delete this line -->

> **Every `- [x]` must name a machine-verifiable artifact.** Ticking a box is a
> claim made by whoever ticked it; it carries no evidence on its own. Close each
> task with an `artifact:` field so the gate can check the claim:
>
> | form | example | adjudicable where |
> |---|---|---|
> | file INSIDE this package | `artifact: design.md` | any repo — survives `plan_graduate` |
> | file | `artifact: packages/lib/src/tools.ts` | any repo (resolved from repo root) |
> | code anchor | `artifact: packages/lib/src/tools.ts:158` | any repo |
> | genuinely none | `artifact: none (decision only — see DD-3)` | any repo |
> | several | `artifact: design.md, src/parse.ts` | the WEAKEST member decides |
> | registered verb | `artifact: verb:plan_closeout` | **specbase only** — see below |
>
> **Default to the path forms.** The last row is not a peer of the others: it is
> the only one whose evidence lives outside the filesystem.
>
> **Name a file inside THIS package by its bare name** (`design.md`), not by
> the repo path (`plans/<slug>/design.md`). The gate resolves a claim against
> the repo root first and then against the package directory, so the bare form
> keeps working after `plan_graduate` moves the package from `/plans/` to
> `/specs/` — the repo-path form names the old location and dies there.
> (graduate now rewrites such claims for you, but writing them move-invariant
> in the first place is one less thing to repair.)
>
> It goes at the END of the checkbox line — the SAME line, not the next one:
>
> ```
> - [x] 1.1 Fix the off-by-one in the row parser — artifact: packages/lib/src/parse.ts:42
> ```
>
> `plan-validate` warns on an unnamed or non-existent artifact; `plan_closeout`
> blocks. Use `none` honestly rather than naming a file that does not exist —
> a broken claim blocks on EVERY package, an honest `none` never does.
>
> **The `verb:` form is adjudicable in ONE repo — not in "node repos".** The
> gate walks up to the nearest ancestor holding BOTH `.git` and `package.json`,
> and then reads `packages/lib/src/tools.ts` **under that ancestor**. Owning a
> `package.json` is NOT enough; that specific file has to be there. Measured
> 2026-09-07 by testing every git repo on this host: **exactly one** can
> adjudicate a `verb:` claim — specbase, which is where the registry lives. If
> you are reading this anywhere else the answer is no, and owning a JS toolchain
> does not change it.
>
> Where the registry is unreachable the claim is UNADJUDICATED, not "wrong":
> `plan-validate` exits **3** ("the probe could not run") instead of 0, and
> `plan-promote … --to verified` refuses — so a single `verb:` claim on a
> checked task pins the package below verified forever. The refusal is on the
> KIND of claim, so only changing the kind clears it — rewording the task around
> a `verb:` will not. **Outside specbase, name a path** (or `none (<reason>)`).
>
> This is deliberate, not a gap to route around: a green light on a registry the
> gate cannot read would be fabricated. `--accept-unverified` exists to record
> that a human accepted an unadjudicated claim; it does not make it adjudicated.

## 1. Specification & Contract (Owner: ◆agent_voice-agent Spec Lead)

- [ ] 1.1 <placeholder contract task> — artifact: <spec.md|design.md|path/to/file.ts>

## 2. Implementation (Owner: ◆agent_voice-agent Worker)

- [ ] 2.1 <placeholder implementation task> — artifact: <path/to/file.ts>

## 3. Verification & Acceptance (Owner: ◆agent_voice-agent QA)

- [ ] 3.1 <placeholder verification task> — artifact: <test-results|audit-report|none (<reason>)>
