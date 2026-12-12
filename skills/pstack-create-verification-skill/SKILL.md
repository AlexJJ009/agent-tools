---
name: pstack-create-verification-skill
description: "Generate a project-local verification skill that drives a CLI, HTTP API or deployment the way its user does and proves behavior from records: exit codes, stdout, JSON output, run IDs, scores, doctor output. Use for /pstack-create-verification-skill, \"make a verify skill for this repo\", or when a project has no scripted way to prove CLI, API or deploy behavior."
disable-model-invocation: true
---

# Create a verification skill

Every serious project needs a scripted way to drive the real system and prove behavior: reach a working instance, exercise a feature the way a user would, and capture evidence a reader can check without replaying the run. This skill generates that as a project-local skill, `verify-<app>`, tailored to the repo. Write it for the next agent, not for a human: it will be read cold, mid-task, by an agent that has never seen the system, usually the cheapest model that can follow a script (the verification runner in the Models table of **pstack-poteto-mode**).

The surfaces here are command lines, HTTP APIs and deployments. Proof is what a command prints and what a second, read-only command reads back.

## 1. Interview the repo, not the user

Answer these from the codebase and its docs. Ask the user only what you cannot observe.

- **Surface:** what does a user actually touch? A CLI, an HTTP API, an operator tool, a deploy pipeline, a library? A repo can have several; pick the primary one and note the rest. The user is whoever runs the command: a researcher submitting jobs, an operator deploying.
- **Run:** which instance does verification drive? A local process the run starts, or a deployed target (a site, a cluster) the run only talks to. For a deployed target: which release is on it (read it back, don't assume), and what the run may change there.
- **Drive:** how does an agent exercise it? Existing harnesses first: the CLI itself with machine-readable output (`--json`), the HTTP API with `curl`, the project's own self-check or smoke commands, fixture inputs. Prefer journeys that need no paid model call.
- **Observe:** what evidence can be captured? The command, stdout, stderr and exit code; JSON output; IDs the system assigned (run IDs, job IDs); scores and their denominators; doctor or health output; receipts and records the system wrote; a read-back through a second command.
- **Isolate:** can two verification runs share the target without corrupting each other? Name what a run owns (the jobs it submitted, a scratch namespace, a config directory) and what it must never touch (other users' jobs, the deployed release, shared caches). If one run can disturb another, say so in the generated skill: refusing to drive beats corrupting someone's results.

Find the oracles while you read: an input with a known answer, a reference that must score full marks and an empty input that must score zero, the previous accepted release to compare against. A check is only as good as something the code under test cannot change.

If the checkout does not install, or the target's doctor fails as-is, fix that first (or report it precisely) before generating. A skill written against a broken base teaches wrong steps.

## 2. Generate the skill

Put `verify-<app>/SKILL.md` where the project keeps its own skills (look at how its existing project skills are laid out and follow that). Give it YAML frontmatter (`name: verify-<app>` and a `description` that names the system, the surface and when to reach for it) and these sections, each grounded in what the interview found, with no placeholders left:

- **Launch:** for a local process, the exact command that starts it and how to tell it is ready. Ready means usable, not just a process answering: a health check can pass while migrations or a cold cache are still running. For a deployed target, launch means selecting the target (site, endpoint, and credentials taken from the user's own config, never written into the skill), confirming the client version, and reading back which release the target runs. Include teardown for anything launched.
- **Doctor:** one read-only command that answers "is this target worth driving?": reachable, the expected release, auth valid, dependencies healthy. Name the lines in its output that must be present. An agent runs it first, and again whenever anything looks off.
- **Drive:** the exact commands from this repo, not examples, with flags that make output stable (`--json`, explicit IDs, pinned versions instead of moving tags). Wait for a state, not a duration: use the system's own wait command or poll its status command, never a fixed sleep.
- **Evidence:** what to capture and where it goes. State the proof standards:
  - exercise the real user path, not internal setters or test-only endpoints;
  - capture the command, stdout, stderr and exit code, and every ID the system assigned;
  - prove a mutation with a read-only second view of the stored result (submit, then read back status and scores with a different command);
  - report a score with its denominator, the count of tasks that errored or were skipped, and the configuration it ran under;
  - compare against an oracle the code cannot change: reference and empty inputs, a known answer, the last accepted release on the same input;
  - use mocks only where a production boundary already isolates the external system;
  - when the safe path is a dry run or test mode, verify what it actually skips by observing (files written, jobs created, network calls) rather than trusting its name.
- **Cleanup:** cancel or delete what this run created, by the IDs it recorded, never by name pattern or "everything of mine". Cleanup removes scratch state, never the evidence: proof artifacts survive the teardown, in a location the skill names (the project's artifact location).
- **Helpers:** any script the skill ships is executable and its invocation is shown in the skill body. A helper the reader has to reverse-engineer is not a helper.

## 3. Seed the feature map

Create `verify-<app>/features/README.md` plus one file per user-facing feature you can identify (aim for the top 3-6 to start, from the CLI's commands, the API's routes and the docs). Follow the shape in [`references/feature-map-example/`](references/feature-map-example/): a README index and one file per feature. Each file answers, from the user's point of view: what the feature is, how to reach it, how to drive it, and what observable end state proves it works. The four H2s are `Sub-features`, `How to get to it (user POV)`, `Driving it with <harness>`, and `Gotchas`.

If the target lacks a precondition a journey needs, the journey reports a failure and the reason goes in that feature's `Gotchas`. Never weaken the journey to make it pass. The map is the repo's maintained verification source; a proof that drives one convenient entry point is incomplete when the map lists others.

Take commands and expected outputs from a real run, not from the docs. Where the docs and a run disagree, the run wins and the disagreement is reported as doc drift.

## 4. Prove the generated skill before handing it over

Run its own instructions end to end once: launch, doctor, drive ONE mapped feature, capture evidence, clean up. After cleanup, confirm that the evidence still exists at the named location and that the jobs the run created are gone. A cleanup that eats the proof or leaves jobs behind fails this step. Fix what fails, and run the cleanup after every failed iteration too. A generated skill that was never executed is a draft, not a deliverable.

Run it on the real target. If you proved it in a stand-in (a local process instead of the deployed site, a test pod instead of a production node), list every step the stand-in did that the target will not: dependencies it installed, network routes it had, config the target derives itself. Those steps stay unverified until a run on the real target covers them.

Then hand one more drive to the verification runner model with only the generated skill as its brief. If it cannot follow the skill without help, the skill is unclear: fix the skill, not the runner.

## 5. Offer the maintenance loop

Point the user at **pstack-maintain-verification-skill** for keeping the map honest as the system changes. Suggest a cadence only if they ask.
