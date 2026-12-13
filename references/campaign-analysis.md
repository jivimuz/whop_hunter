# Campaign Analysis, Scoring & Task Classification Reference

## 1. Hard Exclusion Filters
Campaigns are automatically marked `eligible = False` if any of the following hold:
1. Status is `expired`, `budget_depleted`, or `paused`.
2. Deadline has already passed.
3. Remaining budget is `$0` or below `scoring.min_budget_remaining_usd` (default `$250`).
4. Payment structure is `unknown` or missing positive payout rates.
5. Effective net CPM (after Content Rewards' 10%/7%/0% creator fee) is below `scoring.min_effective_cpm_usd` (default `$0.50/1K`).
6. Minimum payout review gate requires more views than `scoring.max_expected_views_for_review` (default `15,000` views).
7. Task requires prohibited actions (fake views, spam, paid entry) or unsupported physical filming with no source pack.

## 2. Weighted Opportunity Score (0–100)
| Factor | Weight | Primary Evidence |
| --- | ---: | --- |
| Revenue Potential | 25% | Net CPM after fee, remaining budget runway, flat bonus, max payout cap |
| Acceptance Probability | 25% | Verified badge, brief detail length, public source links, review view gate, user's own historical approval rate (explicitly labeled as an **estimate** with evidence) |
| Competition Level | 20% | Observed `participants_count`, remaining budget per participant, budget utilization % (assigned neutral `50/100` labeled `unavailable` if missing — never fabricated) |
| Production Difficulty | 15% | Classified workflow complexity, multi-platform reuse, direct source availability |
| Time Efficiency | 15% | Expected production minutes per deliverable vs. expected return and cross-posting leverage |

## 3. Task Classification Matrix
- `video_clipping` -> Handled by `scripts/video_clipper.py` (FFmpeg 9:16 pipeline)
- `social_media_post` -> Handled by `ModularTaskExecutor._execute_social_post`
- `graphic_design` -> Handled by `ModularTaskExecutor._execute_graphic_design` (Pillow PNG generator)
- `copywriting` -> Handled by `ModularTaskExecutor._execute_copywriting`
- `research` -> Handled by `ModularTaskExecutor._execute_research`
- `digital_task` -> Handled by `ModularTaskExecutor._execute_digital_package`
- `unsupported` -> Honestly refused; never pretends to execute unavailable capabilities
