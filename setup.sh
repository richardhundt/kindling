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

# The lead plans: projects, tasks and what each depends on.
for scope in Project:read Project:write Task:read Task:write; do
  service grant "$kb" Work/lead "$scope"
done
# The reviewer reads the board and the task.
for scope in Project:read Task:read; do
  service grant "$kb" Work/reviewer "$scope"
done
# The bridge writes what each message says of its task, and keeps its place.
for scope in Task:read Task:write knowledge.marks:read knowledge.marks:write; do
  service grant "$kb" bridge "$scope"
done
# The operator reads the board too, and operates the deployment: every entry
# of the log, the parked turns, and the consumers of the log.
for scope in Project:read Task:read runtime.log:read runtime.parked:read runtime.parked:write runtime.consumers:read runtime.consumers:write; do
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
