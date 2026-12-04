# 016 The lead of two protocols is two roles, and a session is for one

class:      awkward
doing:      giving Olga, the lead of `Work`, the lead of `Plan` too, so that she asks for a plan and assigns its tasks from one page.
expected:   that one person who leads both protocols signs in once. Nowhere says so; `docs/server.md`, "Known limits", says the opposite: "A session is for one role. A person with two roles signs in again, with the key, to change."
got:        a role is named by its protocol (`docs/runtime.md`, "A role of a protocol is the right to act as it"), so `Plan/lead` is a role apart from `Work/lead`. Olga is bound to both; her sign-in with no role is now `RoleNeeded`, and a session is for one of the two. The grants are per role too, so `Plan/lead` is given again what `Work/lead` reads. A browser keeps one cookie for the deployment, so the page cannot hold both sessions: to go from planning to assigning she signs in again, with her key.
workaround: `setup.sh` binds olga to `Plan/lead` and grants it the reads again (`# friction 016`); the tests sign her in twice, once to each role (`tests/people.py`, `signed_in`); the page asks for the role at sign-in and has her sign in again to change it (`ui/src/app.ts`, `// friction 016`).
easier if:  a person who holds a role in each of several protocols could act in each from one session.
