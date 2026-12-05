# 020 Correcting the worker's entry does not bring back the runtime that was given up

class:      awkward
doing:      step 4 of iteration 4: the operator corrects the deployment file, sends `SIGHUP`, and the waiting task is taken up.
expected:   that the kernel replaces the part that changed and that the failed part is active again (`docs/iteration-4.md`, step 4).
got:        the part that changed is `worker` and the part that failed is `runtime` (note 019). On `SIGHUP` with `function: "kindling.worker:worker"` in place of `broken`, the run said `the deployment file was applied: replaced worker`, and nothing else: `worker` stayed `pending`, waiting for `Runtime`, and `runtime` stayed `failed`, so the task waited on. That is what firebox's `docs/kernel.md` says: `apply` "leaves a plugin of the same class with equal settings alone", and a failed plugin is not mounted again "until it is replaced". A second `SIGHUP`, with the `runtime` entry changed as well (`retry.delay` 1.0 to 1.5), said `replaced runtime`; the eight parts were mounted, the worker was asked at once and sent `Patch1`, and the task went on.
workaround: the operator's correction also changes a setting of the `runtime` entry, so that `apply` replaces it. The test of step 4 does so (`tests/test_parts.py`, `# friction 020`), and the README tells the operator. A setting that means nothing to the change is changed only to have the part mounted again.
easier if:  a hangup could have a failed part tried again without a change to its own entry.
