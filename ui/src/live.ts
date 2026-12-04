// What keeps a page level with the deployment: the stream of the log, which
// the browser opens with the session cookie, and a look every few seconds.

import { API } from "./api";

const EVERY = 2000;

export class Live {
  private events?: EventSource;
  private timer?: number;

  /** *changed* is called on each entry of the stream that the role sees,
   * and every few seconds while *busy* says so. */
  constructor(
    private readonly changed: () => void,
    private readonly busy: () => boolean,
  ) {}

  start(): void {
    this.events = new EventSource(API + "/events?from=latest", { withCredentials: true });
    this.events.onmessage = () => this.changed();
    // A role's stream has only the messages that it sent or received: the
    // lead sees no patch and no return.  So the page looks again while a
    // task is in flight.
    // friction 003
    this.timer = window.setInterval(() => {
      if (this.busy()) this.changed();
    }, EVERY);
  }

  stop(): void {
    this.events?.close();
    window.clearInterval(this.timer);
  }
}
