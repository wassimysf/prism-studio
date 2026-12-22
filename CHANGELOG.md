# Changelog

## 6.0.0 (2026-12-22)

A rebuild for use by teams. It audits only what you import; nothing is preloaded.

### Removed

- All demo content: seven generated example studies, the guided example, the built-in faulty and compliant experiments,
  the 56-case benchmark, recorded results, slide decks, reports and presentation scripts.
- The "simulated agent" and its replay animation. Checks now run directly and say what they did.
- The older second server and interface.

### Added

- Eight checks on imported records. They cover all nine problem types that version 5 could only show on its built-in
  experiments, plus growth rates.
- Model connections for any provider, including fully custom JSON APIs. Version 5 supported Gemini and OpenAI.
- Data sources: import records from any HTTP API.
- Claims are matched to checks and get their own result.
- Sign-in with roles, API tokens, company sign-in, activity log.
- PostgreSQL, several replicas, migrations, container image, Kubernetes files, health checks, metrics, CI.
- Projects, files and audits can be deleted.
- Reports in any script, including Arabic and Chinese.

### Fixed

Version 5 gave wrong or missing results in these cases. Each now has a test.

- Files were cut at 250,000 characters without saying so, so problems further down were missed.
- A correctly rounded metric was reported as a contradiction.
- With two predictions files, a correct metric was compared with both and reported as wrong.
- Records from the same day were always treated as overlapping in time.
- Labels written as `1` and `1.0` were treated as different, turning a perfect score into zero.
- Run lists further than 2,800 characters into a JSON file were not checked.
- Common column names such as `patient_id` were not recognised.
- The API documentation page was blank because the security policy blocked it.

### Upgrading

Projects from version 5 are not converted. Import their files again.
