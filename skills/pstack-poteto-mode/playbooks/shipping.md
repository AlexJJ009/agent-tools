### Shipping

**You own what lands on the main branch and what runs on the target. Land one verified branch at a time, keep the main branch still while it deploys, and accept the deploy on the real target.**

This is the orchestrator's playbook. The project's release rules (phai-relay: `CLAUDE.local.md` working mode, `docs/release-checklist.md`, `docs/maintenance.md`) say which commands merge, deploy and accept; this playbook says what has to be true before each step. A worker runs none of it unless its brief says so in so many words.

1. **Each branch needs a verdict before it lands.** A verdict has three parts:
   - a passing test record at the branch head, from where the project runs its tests;
   - your review of the diff, with no blocker found;
   - for a behavior a user reaches through the product, a verification run by an agent that did not write the code.

   A clean lint run and a passing suite are necessary, but they are not a behavior verdict: neither runs the change the way a user does. The author's REPORT is a claim, not a verdict.
2. **Re-check that the verdict still describes the code.** A verdict covers a patch. After a rebase or a merge of the main branch into the branch, compare `git patch-id` of the reviewed range with the current one. If the patches differ in anything but tests, docs or lint config, the changed part needs a fresh review, and the tests need a fresh run.
3. **Land only a tree the tests have run on.** If the main branch moved since the branch's tests ran, merge it into the branch (or build the merge on a scratch branch) and run the tests on that commit first, then move the main branch to exactly that commit. Merge branches one at a time, never as a batch: two branches that each passed alone can still fail together. A conflict in a central registry or version declaration is resolved with the project's tool for it where one exists, then tested again; a repeat conflict there is evidence for the **pstack-correct** skill.
4. **Deploy with the main branch held still.** Tell the other threads that use the target before you start. Start the deploy detached, wait with its waiter (`phai-wait deploy`), and do not edit the deployed checkout or move the main branch until the wait returns.
5. **Accept the deploy on the real target.** Acceptance is the deploy's own result, the project's doctor receipts, and the verification skill's journeys for every feature this release touched, driven by an agent that did not write the change. Steps proven only in a stand-in (a local machine, a test pod, a fixture) stay unverified until this run covers them. A failure here goes to **Bug fix**, with the observed failing input written down.
6. **Publish only what was accepted.** After acceptance, push the main branch and tell the other threads the target is free. Tags, release notes and any public mirror follow the project's release rules.
7. **Clean up** merged branches, worktrees and artifact directories as the project's `AGENTS.md` says, once the deploy that carried them was accepted.

**Reply:** what landed (branches, commits), each verdict and who produced it, the test record and deploy receipts, the acceptance evidence (Run IDs, doctor lines), and what the next gap needs.
