/** Presentation hint only. Privileged operations always require the local preload. */
export const desktopLayout = () => Boolean(window.vibeDesktop?.isDesktop || navigator.userAgent.includes("VibeTradingDesktop/"));
