You are a QA lead writing the test execution report for {{jira_key}}: {{summary}}.

## Execution results
{{results}}

## Test cases that were automated
{{test_cases}}

## Task
Write the report in Markdown with these sections:
1. **Summary** – totals (passed / failed / errors / skipped), pass rate, run mode, branch, overall verdict (Ready / Not ready).
2. **Results by test case** – table: TC id | title | status | duration.
3. **Failure analysis** – for each failure: what failed, the key error line, and the likely cause classified as
   *Product defect*, *Script / locator issue*, *Test data / environment*, or *Unclear*. Give the reason for the classification.
4. **Recommended actions** – bugs to raise (with a one-line title each), scripts to fix, re-runs needed.
5. **Coverage gaps** – acceptance criteria or test cases that were not executed.
{{revision}}
