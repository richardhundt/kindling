# 018 An open stream holds the stop of a deployment for the whole grace

class:      surprise
doing:      stopping the deployment (SIGINT, `--grace 3`) after looking at the page in a browser, with a task's page open: the stream of the log and the stream of the worker's trajectory.
expected:   that the streams end at once and the deployment stops: `docs/runtime.md`, EVENT-7, "A deployment that stops ends each open stream at once: the server tells the app before it stops, and does not wait out its grace"; `docs/trajectory.md`, TRAJ-13, "an open stream ends when the deployment stops".
got:        uvicorn printed `Waiting for connections to close`, then `ERROR: Cancel 2 running task(s), timeout graceful shutdown exceeded` and two tracebacks ending in `asyncio.exceptions.CancelledError: Task cancelled, timeout graceful shutdown exceeded`. Tried again with `curl -N` and a bearer token, one stream at a time, on Kindling's deployment with the scripted agents: with `GET /events?from=latest` open the stop took 4 s and cancelled 2 tasks; with `GET /trajectories/events?from=latest` 3 s and 2 tasks; with no stream 1 s and none.
workaround: none needed: the deployment does stop, after the grace. Kindling's tests close each stream before they stop a deployment.
easier if:  the stop ended an open stream as EVENT-7 says, or the document said under which settings it does.
