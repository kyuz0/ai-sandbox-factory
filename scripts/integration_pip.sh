# Sourced only by the container integration setup steps. The PR test merge
# and its reviewed merge share parents, even when the merge times differ.
if [[ -z ${CANDIDATE_INDEX_FILE:-} && ( $GITHUB_EVENT_NAME == pull_request || $GITHUB_EVENT_NAME == push ) ]]; then
    read -r _ base head extra <<< "$(git rev-list -1 --parents HEAD)"
    if [[ -n $head && -z $extra ]]; then
        read -r latest cutoff <<< "$(git log --no-walk=sorted -1 --format='%ct %cI' "$base" "$head")"
        age=$(( $(date +%s) - latest ))
        # Never hold a stale branch or a rerun to an old package index.
        if (( age >= 0 && age < 86400 )); then
            export PIP_UPLOADED_PRIOR_TO="$cutoff"
            echo "Integration package cutoff: $PIP_UPLOADED_PRIOR_TO" >&2
        fi
    fi
fi
