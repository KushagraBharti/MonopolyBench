Run `node contracts/validate-contracts.mjs` from the repository root.
If the validator needs dependencies, run `npm ci --prefix frontend`.

The validator compiles all schemas and named definitions. It checks examples,
board data, taxonomy, research registries, campaigns, frozen records and micro
fixtures. An example or scenario passing schema checks still needs the engine
or fixture validator to establish legality.

When the protocol changes, update versioned schemas, TypeScript declarations,
examples, producers, readers and the tests that exercise the affected boundary.
Register new examples in validate-contracts.mjs. Keep historical reports readable.
Use the engine for game rules and snapshots. Keep scoring and review metadata
out of model inputs. See docs/artifact_reference.md for saved-file semantics.
