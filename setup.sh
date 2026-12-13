#!/bin/sh
# Make what Kindling's deployment keeps, under .data/: the knowledge base
# with its ontology, the protocol's roles and their grants, and the
# principals.  Each key is written to .data/keys/<name>, never printed.
#
#   ./setup.sh                              # from the root of the checkout
#
# Run it once, while the deployment does not run; it refuses a .data/kb
# that is there.  KINDLING_DATA names another directory (the tests use it).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
if [ -n "${PYTHON:-}" ]; then
  python=$PYTHON
elif [ -x "$here/_venv/bin/python" ]; then
  python=$here/_venv/bin/python
elif [ -x "$here/.venv/bin/python" ]; then
  python=$here/.venv/bin/python
else
  python=$(command -v python3)
fi
data=${KINDLING_DATA:-$here/.data}
kb=$data/kb
service() { "$python" -m tinderbox.service "$@"; }

mkdir -p "$data/keys"
chmod 700 "$data/keys"
service create "$kb" --ontology "$here/ontology.yml"
service load "$kb" "$here/protocols/work.protocol.json"
service load "$kb" "$here/protocols/plan.protocol.json"
service load "$kb" "$here/protocols/triage.protocol.json"
service load "$kb" "$here/protocols/integrate.protocol.json"
service load "$kb" "$here/protocols/slice.protocol.json"

# The lead plans: projects, tasks, what each depends on and which component
# it is about.  She reads a project's makeup, follows every message of the
# log and what the agent did in each turn, and sees the parked turns;
# releasing one stays the operator's.
for scope in Project:read Project:write Task:read Task:write Component:read Document:read Section:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read Convention:read Convention:write OperatingProfile:read OperatingProfile:write SkillArtifact:read SkillArtifact:write knowledge.silver:write runtime.log:read runtime.parked:read trajectory.events:read forge.sync:read forge.sync:write health.models:read health.models:write integrate.queue:read integrate.queue:write; do
  service grant "$kb" Work/lead "$scope"
done
# The lead is also the lead of Plan, a role of its own with grants of its
# own: she asks for a plan and accepts or declines each proposal, and reads
# what she reads as the lead of Work, with what the planner did.  A session
# is for one role, so she signs in to the one or the other.
# friction 016
for scope in Project:read Task:read Component:read Document:read Section:read runtime.log:read trajectory.events:read health.models:read; do
  service grant "$kb" Plan/lead "$scope"
done
# The lead is also the lead of Triage: submits tasks for classification and
# decides escalated tasks (Approve / Defer / Drop).
for scope in Project:read Task:read Component:read Document:read Section:read runtime.log:read runtime.parked:read trajectory.events:read health.models:read integrate.queue:read; do
  service grant "$kb" Triage/lead "$scope"
done
# Integrate roles: lead opens/flushes batches, resolver fixes single-task
# conflicts in a confined worktree, reviewer inspects and approves/rejects.
for scope in Project:read Task:read Component:read Document:read Section:read runtime.log:read runtime.parked:read trajectory.events:read health.models:read integrate.queue:read integrate.queue:write; do
  service grant "$kb" Integrate/lead "$scope"
done
for scope in Project:read Task:read Component:read Document:read Section:read; do
  service grant "$kb" Integrate/resolver "$scope"
done
for scope in Project:read Task:read Component:read Document:read Section:read runtime.log:read trajectory.events:read health.models:read integrate.queue:read; do
  service grant "$kb" Integrate/reviewer "$scope"
done
# The planner, the agent of agent.yml, reads the project, its components,
# their documents and sections, and the tasks that are there; nothing else.
for scope in Project:read Task:read Component:read Document:read Section:read; do
  service grant "$kb" Plan/planner "$scope"
done
# The reviewer reads the board, the task and the makeup, verifies acceptance
# criteria, distills recurring pitfalls into Convention nodes, and follows
# every message of the log and what the agent did in each turn.
for scope in Project:read Task:read Component:read Document:read Section:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read Convention:read Convention:write runtime.log:read trajectory.events:read health.models:read; do
  service grant "$kb" Work/reviewer "$scope"
done
# The specifier, explorer, challenger, and readiness gate inspect the workspace
# read-only, read prior notes and conventions, and produce + audit specs/dossiers.
for scope in Project:read Task:read Component:read Document:read Section:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read Convention:read; do
  service grant "$kb" Work/specifier "$scope"
  service grant "$kb" Work/explorer "$scope"
  service grant "$kb" Work/challenger "$scope"
  service grant "$kb" Work/readiness "$scope"
  service grant "$kb" Slice/specifier "$scope"
done
# The worker reads symbolic context, updates acceptance criterion evidence, and
# records PassNotes (completed/remaining/dead_ends) for fresh-context continuations.
for scope in Project:read Task:read Component:read Document:read Section:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read PassNote:write Convention:read; do
  service grant "$kb" Work/worker "$scope"
  service grant "$kb" Slice/worker "$scope"
done
for scope in Project:read Task:read Component:read Document:read Section:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read Convention:read; do
  service grant "$kb" Slice/reducer "$scope"
done
for scope in Project:read Task:read Component:read Document:read Section:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read Convention:read runtime.log:read trajectory.events:read; do
  service grant "$kb" Slice/lead "$scope"
done
# The bridge writes what each message says of its task, makes a task that
# the lead accepted with its links to its project and its component, and
# keeps its place.
for scope in Task:read Task:write Project:read Component:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read PassNote:write Convention:read Convention:write knowledge.marks:read knowledge.marks:write; do
  service grant "$kb" bridge "$scope"
done
# The convention promoter evaluates Bronze Convention candidates and lifts
# corroborated, task-witnessed conventions to Silver (holding knowledge.silver:write,
# never knowledge.gold:write).
for scope in Convention:read Convention:write Task:read knowledge.marks:read knowledge.marks:write knowledge.silver:write; do
  service grant "$kb" promoter-conventions "$scope"
done
# The reflector observes completed enactments and proposes Bronze hypotheses
# (Convention, OperatingProfile, SkillArtifact). It deliberately holds NO
# knowledge.silver:write or knowledge.gold:write so it can propose but never ratify.
for scope in Project:read Component:read Task:read PassNote:read Convention:read Convention:write OperatingProfile:read OperatingProfile:write SkillArtifact:read SkillArtifact:write knowledge.marks:read knowledge.marks:write runtime.log:read trajectory.events:read; do
  service grant "$kb" reflector "$scope"
done
# The forge reconciler mirrors configured Forgejo projects, imports open
# issues as tasks, and records opened pull requests on those tasks.
for scope in Project:read Project:write Task:read Task:write runtime.log:read; do
  service grant "$kb" forge "$scope"
done
# The operator puts a project's makeup into the knowledge base (python -m
# kindling.makeup), reads the board, and operates the deployment: every
# entry of the log, the parked turns, and the consumers of the log.
# kindling.parts:read is Kindling's own noun: the parts of the deployment and
# their changes (src/kindling/parts.py).
for scope in Project:read Project:write Component:read Component:write Document:read Document:write Section:read Section:write Task:read AcceptanceCriterion:read AcceptanceCriterion:write PassNote:read PassNote:write Convention:read Convention:write OperatingProfile:read OperatingProfile:write SkillArtifact:read SkillArtifact:write knowledge.silver:write knowledge.gold:write runtime.log:read runtime.parked:read runtime.parked:write runtime.consumers:read runtime.consumers:write trajectory.events:read kindling.parts:read forge.sync:read forge.sync:write health.models:read health.models:write integrate.queue:read integrate.queue:write; do
  service grant "$kb" operator "$scope"
done

person() {  # name role
  umask 077
  service add "$kb" "$1" > "$data/keys/$1"
  service bind "$kb" "$1" "$2"
}
person olga Work/lead
service bind "$kb" olga Plan/lead
service bind "$kb" olga Triage/lead
service bind "$kb" olga Integrate/lead
service bind "$kb" olga Slice/lead
person rita Work/reviewer
service bind "$kb" rita Integrate/reviewer
person oscar operator

echo "made $kb: the ontology, the roles and grants of Plan, Triage, Work and Integrate, and olga, rita and oscar; their keys are in $data/keys/"
