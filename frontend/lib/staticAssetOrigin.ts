export function parseStaticAssetOrigin(value: string | undefined): string | undefined {
  if (!value) return undefined;

  // Reject extra URL components before URL normalization can erase them.
  const match = /^https?:\/\/([^/\\?#@\s]+)\/?$/i.exec(value);
  const authority = match?.[0] === value ? match[1] : undefined;
  const url = authority && URL.parse(value);
  if (
    authority && url &&
    /^(?:[\w.-]+|\[[a-f0-9:]+\])$/i.test(url.hostname) &&
    (url.protocol === "https:" || /^(?:localhost|127\.0\.0\.1)(?::\d+)?$/i.test(authority))
  ) {
    return url.origin;
  }

  throw new Error(
    "STATIC_ASSET_ORIGIN must be an HTTPS origin with no path, query, credentials or hash. " +
      "HTTP is allowed only for localhost or 127.0.0.1.",
  );
}
