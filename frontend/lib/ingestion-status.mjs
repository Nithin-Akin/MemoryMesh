/** Keep POST creation/replay metadata authoritative while GET polling updates status. */
export function mergePolledIngestionStatus(status, created) {
  return { ...status, created };
}
