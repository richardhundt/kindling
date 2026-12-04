#!/bin/sh
# Make what Kindling's deployment keeps, under .data/: the knowledge base
# with its ontology, the protocol's roles and their grants, and the
# principals.  Each key is written to .data/keys/<name>, never printed.
#
#   apps/kindling/setup.sh                  # from the root of the checkout
#
# Run it once, while the deployment does not run; it refuses a .data/kb
# that is there.  KINDLING_DATA names another directory (the tests use it).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
python=${PYTHON:-$here/../../_venv/bin/python}
data=${KINDLING_DATA:-$here/.data}
kb=$data/kb
service() { "$python" -m tinderbox.service "$@"; }

mkdir -p "$data/keys"
chmod 700 "$data/keys"
service create "$kb" --ontology "$here/ontology.json"
service load "$kb" "$here/protocols/work.protocol.json"

# The lead plans: projects, tasks, what each depends on and which component
# it is about.  She reads a project's makeup, follows every message of the
# log and what the agent did in each turn, and sees the parked turns;
# releasing one stays the operator's.
for scope in Project:read Project:write Task:read Task:write Component:read Document:read Section:read runtime.log:read runtime.parked:read trajectory.events:read; do
  service grant "$kb" Work/lead "$scope"
done
# The reviewer reads the board, the task and the makeup, and follows every
# message of the log and what the agent did in each turn.
for scope in Project:read Task:read Component:read Document:read Section:read runtime.log:read trajectory.events:read; do
  service grant "$kb" Work/reviewer "$scope"
done
# The worker, the agent of agent.yml, reads the project, the task, the
# components and their documents, and nothing else.
for scope in Project:read Task:read Component:read Document:read Section:read; do
  service grant "$kb" Work/worker "$scope"
done
# The bridge writes what each message says of its task, and keeps its place.
for scope in Task:read Task:write knowledge.marks:read knowledge.marks:write; do
  service grant "$kb" bridge "$scope"
done
# The operator puts a project's makeup into the knowledge base (python -m
# kindling.makeup), reads the board, and operates the deployment: every
# entry of the log, the parked turns, and the consumers of the log.
for scope in Project:read Project:write Component:read Component:write Document:read Document:write Section:read Section:write Task:read runtime.log:read runtime.parked:read runtime.parked:write runtime.consumers:read runtime.consumers:write trajectory.events:read; do
  service grant "$kb" operator "$scope"
done

person() {  # name role
  umask 077
  service add "$kb" "$1" > "$data/keys/$1"
  service bind "$kb" "$1" "$2"
}
person olga Work/lead
person rita Work/reviewer
person oscar operator

echo "made $kb: the ontology, Work's roles and grants, and olga, rita and oscar; their keys are in $data/keys/"
