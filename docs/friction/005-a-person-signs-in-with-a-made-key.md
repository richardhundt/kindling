# 005 A person made by the operator's commands signs in with 32 random bytes

class:      surprise
doing:      making Olga and Rita, two people who sign in at the page with a name and something they type
expected:   a way from a shell to give a person a key of their own, as `docs/identity.md` says one can: "A key is made here by default: 32 random bytes. One can be given ... A person can have one, and it is hashed the same way."
got:        `python -m tinderbox.service add DIR NAME` and `rekey` take no key: each prints one that it made. `POST /principals` and `POST /principals/{name}/key` over HTTP do take one (`NewPrincipal.key`, `NewKey.key`), but they need a principal with `principals:write` first, and that one is made by the command. So a person at Kindling's page pastes a 43-character key from a file under `.data/keys/`.
workaround: `setup.sh` writes each key to `.data/keys/NAME`, and the sign-in form says so. Nothing else.
easier if:  a `--key-from FILE` (or a prompt) on `add` and `rekey`, or one sentence in `docs/identity.md` that the commands always make the key.
