# 013 `docs/runtime.md` says that a browser cannot open the stream and that a session is not built

class:      docs
doing:      the page's stream of the log for the lead and the reviewer, opened by the browser's `EventSource` with the session cookie (iteration 2, story step 6)
expected:   one answer in the documents to "can a page in a browser open `GET /events`?"
got:        two. `docs/server.md`, "For a page in a browser", says yes, with `new EventSource(api + "/events", { withCredentials: true })`, and SESSION-2 holds it ("the stream of events too"). `docs/runtime.md`, "Known limits", says no: "A browser's own `EventSource` cannot open the stream. It sends no bearer token. ... A session for a browser is not built", and "No page for a person ... a page needs a session, which is not built". Kindling's page, as iteration 1 built it, follows `server.md`, and the tests hold the stream with the cookie.
workaround: none needed; I went by `server.md` and the tests.
easier if:  the two limits in `docs/runtime.md` taken out or pointed at `docs/server.md`.
