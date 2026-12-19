"""The regenerated shared files (#158, #180): ONE home, read by stack-land.

A hand merge of a generated file is wrong, so a member whose conflict is confined to these defers to the next stack.
Regen EXECUTION (#180) is opt-in: stack-land regenerates instead only when STACK_LAND_REGEN_RECIPE (a repo-relative
executable the TARGET repo ships, read from origin/main) and STACK_LAND_REGEN_SANDBOX (the #181 sandbox argv prefix)
are both set; unset = this defer."""

GENERATED_FILES = ("autobot-frontend/src/types/generated/api.ts", "autobot-slm-frontend/src/types/generated/api.ts",
                   "openapi.json")
