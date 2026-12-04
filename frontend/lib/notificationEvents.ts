export const NOTIFICATIONS_READ_EVENT = "aspirova:notifications-read";

export interface NotificationsReadDetail {
  userId: string;
  unread: number;
  ids?: number[];
}

export function notifyNotificationsRead(detail: NotificationsReadDetail) {
  window.dispatchEvent(new CustomEvent(NOTIFICATIONS_READ_EVENT, { detail }));
}
