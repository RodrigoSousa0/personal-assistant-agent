# EvalMatrix

A table that answers an ablation question: with everything else held equal, what does each part add? Rows are conditions, columns are task families, cells are cases passed.

The figures in the preview are placeholders, not results.

## Anatomy

- Head: the question as the title, one sentence saying what a cell counts and what is held equal, and a segmented control between "Passed" and "Against baseline".
- `table.hy-table.hy-matrix`: a row header per condition (the baseline is tagged), a numeric column per family, and a total.
- `td.hy-matrix__cell` takes `--v` from 0 to 1 and shades itself with `positive` up to 30%. The best value in each column is bold.
- Foot: how to read the shading, and any caveat.

## Rules

- Cells show counts with their denominator ("7 of 10"), not percentages: with ten cases a percentage hides how little data there is.
- The baseline row is first and named. "Against baseline" shows differences with a sign.
- State what is held equal in the head. A comparison without that sentence is not a comparison.
- Shading is a second signal; the number is always in the cell.
- Five rows and five columns at most on one screen. More than that, split by family.
- Label placeholder or preliminary figures as such, in the card.

## Related

Heatmap for a confusion matrix, DataTable for per-case results, StatCard for the single headline number.

## Don't

- Don't colour "worse than baseline" red by default; a negative number already says it.
- Don't average families with different numbers of cases without saying so.
