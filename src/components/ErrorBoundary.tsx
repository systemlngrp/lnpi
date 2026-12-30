import React from "react";

type ErrorBoundaryProps = {
  children: React.ReactNode;
  /** When this value changes (e.g. the route), a previous error is cleared. */
  resetKey?: string;
};

type ErrorBoundaryState = { error: Error | null };

/** Shows a message in place of a crashed page. Without it, React removes the whole app and leaves a blank screen. */
export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  declare props: Readonly<ErrorBoundaryProps>;
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    console.error("[ErrorBoundary] Page crashed:", error, info.componentStack);
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      (this as React.Component<ErrorBoundaryProps, ErrorBoundaryState>).setState({ error: null });
    }
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;

    return (
      <div role="alert" className="m-4 rounded border border-black bg-white p-6 shadow-sm">
        <h2 className="mb-2 text-xl font-bold uppercase text-black">This page could not be shown</h2>
        <p className="mb-2 text-sm text-black">Please reload the page. If it happens again, send this message to support:</p>
        <p className="mb-4 break-words rounded bg-slate-100 p-2 font-mono text-xs text-slate-700">
          {String(error?.message || error)}
        </p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="rounded border border-black bg-black px-4 py-2 text-sm font-bold text-white hover:bg-slate-800"
        >
          Reload page
        </button>
      </div>
    );
  }
}
