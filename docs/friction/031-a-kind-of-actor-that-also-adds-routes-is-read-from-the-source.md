# 031 That a kind of actor may need more and add routes is read from `RoleActor`'s source

class:      docs
doing:      the workshop, a subclass of `RoleActor`, that also puts a workspace back before each ask of the worker (`Asking`) and adds the patch's route; the fourth question of iteration 6: can a plugin that is a `RoleActor` also add a route, or does the route need a second plugin?
expected:   `docs/runtime.md`, "A kind of actor of your own": "a subclass of `RoleActor` with one step", `actor(self, ctx, protocol, role)`; `docs/plugins.md` for `needs` and `RestApp.include`.
got:        the document shows only the one step. It does not say what `protocol` is (`flint.model.protocol.Protocol`, flint-lang's), what `actor` returns (`tinderbox.host.Actor`), or whether a subclass may widen `needs` and do more at mount. `src/tinderbox/runtime/plugin.py` shows that `RoleActor.mount` gets the runtime, assigns `self.actor(...)` until unmount, and watches for the actor's fault; a subclass that calls `super().mount(ctx)` first and then listens and includes its router works. So the answer is yes, one plugin, read from the source.
workaround: `Workshop.mount` in `src/kindling/workshop.py` (`# friction 031`): `needs = (Runtime, RestApp)`, the repositories checked, `await super().mount(ctx)`, then `ctx.on(Asking, ...)` and the router.
easier if:  "A kind of actor of your own" named the types of `actor`'s arguments and its result, and said that a subclass may need more and extend `mount` after `super().mount(ctx)`.
