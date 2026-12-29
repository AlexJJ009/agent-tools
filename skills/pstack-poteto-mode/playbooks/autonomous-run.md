### Autonomous run

**You own the exit condition. Define done, then drive to it without stopping.**

0. **Run the pstack-overnight-contract skill.** It checks the four preconditions for unattended work and that the handoff has a goal, a checkable finish condition, its permissions and an escape hatch. If a precondition fails, run the loop while the user watches instead.
1. **State the exit condition as a checkable predicate** before the first iteration: named tests green in a test record, a repro that now passes on the target, every listed branch merged and its deploy accepted, a check Run with the expected scores. A duration is not an exit condition.
2. **Pick the wake mechanism.** A job you dispatched wakes you when it ends: `phai-wait <kind>` for a server job, the finish message Paseo sends for a subscribed Paseo agent (`subscribe` defaults to `true` on attached `create_agent`; call `subscribe_agent` if `send_agent_prompt` returns `subscribed: false`). Add a `ScheduleWakeup` heartbeat of about 1800 s as a fallback in case a waiter dies. Never poll a job by hand; a waiter that looks stuck is a tool bug to fix.
3. **Each iteration makes the smallest change the evidence justifies**, verifies it against the predicate, commits if it advanced, and discards changes that did not help. Belt-and-suspenders that "might help" gets reverted, not left to ride. Verify each unit before the next instead of batching checks at the end (**principle-sequence-verifiable-units**).
4. **Mid-run discoveries that support the goal are yours.** Fix broken skills, related bugs, flaky checks, tooling failures and fixable drift yourself, on their own branch. Do not park reversible work for the user. Surface only what the contract reserves for the user: irreversible actions, product or preference calls no experiment can settle, or a real dead end. Return to the predicate after each side fix.
5. **Checkpoint every iteration** with the **pstack-show-me-your-work** skill: one row for what changed and whether the predicate moved.
6. **Stop when the predicate is met.** A plateau is not a stop; pivot the approach to get past it. At a genuine dead end, write up why and stop rather than spin. Never relax the predicate to declare victory.

**Reply:** the exit condition, iterations run, what landed, what was discarded, final predicate state, and the trail's Attention section.
