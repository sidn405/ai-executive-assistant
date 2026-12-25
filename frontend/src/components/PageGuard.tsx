import { Component, type ReactNode } from "react";
import { textButton } from "./Form";

type Props = { path: string; children: ReactNode };
type State = { path: string; broken: boolean };

/** Keeps a page that breaks from taking the menu and every other page down with it. */
export class PageGuard extends Component<Props, State> {
  state: State = { path: this.props.path, broken: false };

  /** Another page gets a fresh start. (A `key` would do that too, but rebuilds pages that work.) */
  static getDerivedStateFromProps({ path }: Props, state: State) {
    return path === state.path ? null : { path, broken: false };
  }

  static getDerivedStateFromError() {
    return { broken: true };
  }

  render() {
    if (!this.state.broken) return this.props.children;
    return (
      <div role="alert">
        <p className="text-bad">Something went wrong on this page.</p>
        <button type="button" onClick={() => window.location.reload()} className={textButton}>Load it again</button>
      </div>
    );
  }
}
