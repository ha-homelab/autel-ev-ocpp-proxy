#!/usr/bin/env bash
# Render the code ConfigMap from this repository's own source file.
#
# A Deployment can mount the proxy source from a ConfigMap instead of running a
# published image. Building that ConfigMap here, from the file you are
# deploying, is what keeps the running pod and this repository from drifting
# apart: there is no second copy of the code to update.
set -euo pipefail

namespace="${OCPP_NAMESPACE:-ocpp-proxy}"
configmap="${OCPP_SOURCE_CONFIGMAP:-ocpp-proxy-src}"
key="${OCPP_SOURCE_KEY:-ocpp_proxy.py}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_file="${1:-$here/ocpp_proxy.py}"

if [[ ! -f "$source_file" ]]; then
  echo "source file not found: $source_file" >&2
  exit 1
fi

if command -v sha256sum >/dev/null 2>&1; then
  digest="$(sha256sum "$source_file" | cut -d' ' -f1)"
else
  digest="$(shasum -a 256 "$source_file" | cut -d' ' -f1)"
fi

echo "source: $source_file"
echo "sha256: $digest"
echo "target: configmap/$configmap (namespace $namespace, key $key)"

kubectl -n "$namespace" create configmap "$configmap" \
  --from-file="$key=$source_file" \
  --dry-run=client -o yaml \
  | kubectl apply -f -

echo "applied. Restart the Deployment so the pod mounts the new code:"
echo "  kubectl -n $namespace rollout restart deployment/<name>"
