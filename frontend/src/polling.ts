/**
 * Runs a refresh at a fixed interval while the tab is visible. Nothing runs in a hidden tab;
 * an overdue refresh runs as soon as the tab is shown again. `last` is shared by the caller,
 * so restarting the poller does not lose or repeat a refresh.
 */
export function startPolling(run: () => void, interval: number, last: { current: number }) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  function arm() {
    clearTimeout(timer);
    if (document.hidden) return;
    timer = setTimeout(() => {
      last.current = Date.now();
      run();
      arm();
    }, Math.max(0, last.current + interval - Date.now()));
  }
  document.addEventListener('visibilitychange', arm);
  arm();
  return () => {
    clearTimeout(timer);
    document.removeEventListener('visibilitychange', arm);
  };
}
