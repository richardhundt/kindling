# 009 An entity whose id has a slash cannot be read by its route

class:      surprise
doing:      reading one document of a project's makeup on the page; a document's id is its project and its path, `tinderbox:docs/server.md`, and a section's `tinderbox:docs/server.md:3`
expected:   `GET /entities/{type}/{id}` with the id encoded, as `docs/server.md`, "The HTTP surface", has it for one entity. The identity of an entity "is the value of the one property that its type marks `identity`, as text" (`docs/knowledge.md`, "The ontology"), and nothing says which text.
got:        `GET /entities/Section/tinderbox:docs%2Fserver.md:3` is 404 with `{"detail":"Not Found"}`: FastAPI's own words for a path that no route has, not the `{"error": "NotFound", ...}` of the surface. The `%2F` is a `/` again before the route is matched. The same entity is found by a list: `GET /entities/Document?document_id=in.("tinderbox:docs/server.md")`. The knowledge tools take the id as it is, so an agent is not hit.
workaround: the page reads documents and sections by lists of their ids, never by `GET /entities/{type}/{id}` (`ui/src/makeup.ts`, marked `// friction 009`).
easier if:  a sentence in `docs/server.md` that an id with a `/` is read by a list, or a route that takes the id as a path (`{id:path}`).
