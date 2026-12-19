# Owner-Chef implementation plan
1. Define fixed task cards and synthetic Git fixtures. Make CLI tests fail first.
2. Persist plans, attempts, budgets, snapshots and receipts in SQLite. Use an exclusive process lock for mutating commands; fail closed on an unfinished intent.
3. Dispatch dependency-ready cards in bounded parallel batches, with one controller and detached worktrees. Merge only validated, disjoint proposals; freeze the integrated tree.
4. Verify frozen data independently with preinstalled local checks, bind receipts to the latest snapshot, and exercise the CLI and crash recovery.
