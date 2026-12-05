// What keeps a page level with the deployment: the stream of the log, which
// the browser opens with the session cookie.  The lead in either of her
// roles, the reviewer and the operator each hold runtime.log:read, so each
// gets every entry of the log, of both protocols.
// Nothing looks again on a timer.

import { API, type Json } from "./api";

export interface Event {
  offset: number;
  entry: Json;
}

export class Live {
  private events?: EventSource;

  /** *heard* is called with each entry of the stream, from the earliest:
   * a page that is loaded again has no last id, so it reads the log from
   * its start to show what happened to each task.  The browser sends the
   * last id itself when it connects again.  *stopped* is called when the
   * browser has given the stream up. */
  constructor(
    private readonly heard: (event: Event) => void,
    private readonly stopped: () => void,
  ) {}

  start(): void {
    this.events?.close();
    // friction 012
    const events = new EventSource(API + "/events?from=earliest", { withCredentials: true });
    events.onmessage = (message: MessageEvent<string>) => this.heard(JSON.parse(message.data) as Event);
    // friction 022: the stream goes with the runtime.  A stream that ends is
    // opened again by the browser, but one that finds the route gone (404,
    // while the runtime is failed) is given up for good.  The page says so,
    // and the person follows again by hand.
    events.onerror = () => {
      if (events.readyState === EventSource.CLOSED) this.stopped();
    };
    this.events = events;
  }

  stop(): void {
    this.events?.close();
  }
}
