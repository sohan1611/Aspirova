export const SERVER_DEFAULT_COUNTRY = "IN";

export function resolveFeedOrder(preference: string | null, hydrated: boolean) {
  const country = hydrated ? preference : SERVER_DEFAULT_COUNTRY;
  return {
    prefer_country: country ?? undefined,
    shouldRefetch: hydrated && country !== SERVER_DEFAULT_COUNTRY,
  };
}
