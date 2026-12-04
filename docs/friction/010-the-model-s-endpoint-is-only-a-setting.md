# 010 Only the key of a model comes from the environment; its endpoint and name must be in a file

class:      awkward
doing:      the deployment with an agent at the worker, where the address of the endpoint and the name of the model are in no file that git keeps (iteration 2, "The model")
expected:   a way to take both from the environment, as the key is: `docs/runtime.md`, "The model of an entry", has `model: {name, url, key_env}`, and `firebox/docs/kernel.md`, "No secret in a file", says "A setting names where a secret is, as the example of Cordis does with the name of a variable". For a deployment that one person runs against several endpoints, the endpoint is as much the machine's own as the key.
got:        `ModelConfig` has `key_env` alone; `url` and `name` are text in the entry, and `name` must be given: `plan` of `tinderbox.yml --patch agent.yml` with no model is `BadEntry ... model Field required`. The kernel reads YAML with no variables in it. The example keeps the endpoint in a patch that `.gitignore` names (`examples/returns-desk/local.yml`); I read that from the example's deployment file, not from a document.
workaround: `agent.yml` names no model; `model.yml`, which `.gitignore` names, has `url`, `name` and `key_env`, and `model.example.yml` beside it has neither the address nor the name. The agent's deployment is then `--patch agent.yml --patch model.yml`, two patches in the right order.
easier if:  `url_env` and `name_env` beside `key_env`, or one sentence in `docs/runtime.md` that the endpoint goes in a patch of the machine's own, as the example does.
