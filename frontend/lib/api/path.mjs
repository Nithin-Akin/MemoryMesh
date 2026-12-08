export function apiPath(path) {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `/backend-api${normalized}`;
}
