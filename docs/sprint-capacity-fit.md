# Fit selected Stories to Sprint capacity

Enter **Maximum story points** in the Sprint Plan form. If the currently
selected Stories exceed that capacity, AgileForge shows the Stories it proposes
to keep or defer and the points that would remain. It considers Stories in
Backlog priority order. Each Story and its unmet prerequisites must fit together,
and shared prerequisites count once. A completed prerequisite outside the
selection can satisfy a dependency without using capacity.

Choose **Apply capacity fit** to defer the displayed Stories in one action.
You can dismiss the proposal, enter a different capacity, or adjust the Story
selection yourself. If the evidence changed or no dependency-safe selection
fits, the dashboard explains why. After applying, confirm dependencies for
the updated selection before generating and reviewing the Sprint Plan.

In a Linux development checkout, preview the same fit with the CLI:

```sh
./agileforge-dev info --profile local --json
./agileforge-dev cli --profile local -- sprint capacity-fit \
  --project-id 1 --max-story-points 6
```

Review `recommended`, `deferred`, and `recommended_story_points`. If the
returned `status` is `fit`, pass the displayed fingerprint and the same
capacity to apply it:

```sh
./agileforge-dev cli --profile local -- sprint apply-capacity-fit \
  --project-id 1 --max-story-points 6 \
  --expected-fingerprint "$fit_fingerprint" \
  --actor operator --idempotency-key "$fit_request_key"
```

Set `fit_fingerprint` to the `fingerprint` from the preview and
`fit_request_key` to a new key for this decision. Repeating the exact command
with the same key replays the original result. If AgileForge rejects the
fingerprint as stale, preview again and review the updated proposal.
