type SonnerToast = typeof import("sonner").toast;
type ToastRequest = (show: SonnerToast) => void;

let requested = false;
let activeToaster: SonnerToast | null = null;
const queue: ToastRequest[] = [];
const listeners = new Set<() => void>();

export function subscribeToToastRequests(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function hasToastRequest() {
  return requested;
}

export function connectToaster(show: SonnerToast) {
  activeToaster = show;
  for (const request of queue.splice(0)) request(show);
  return () => {
    if (activeToaster === show) activeToaster = null;
  };
}

function requestToast(request: ToastRequest) {
  if (activeToaster) {
    request(activeToaster);
    return;
  }
  queue.push(request);
  if (requested) return;
  requested = true;
  for (const listener of listeners) listener();
}

export const toast = Object.assign(
  (...args: Parameters<SonnerToast>) => requestToast(show => show(...args)),
  {
    success: (...args: Parameters<SonnerToast["success"]>) => requestToast(show => show.success(...args)),
    error: (...args: Parameters<SonnerToast["error"]>) => requestToast(show => show.error(...args)),
    info: (...args: Parameters<SonnerToast["info"]>) => requestToast(show => show.info(...args)),
  },
);
