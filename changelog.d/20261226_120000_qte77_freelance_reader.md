### Added

- `ajoa-kit freelance` reads the freelancermap searches in the private `config/freelance.json` into `results/freelance/`, with its own corpus and weekly trend. Off by default, one page per search, plain HTTP only, never published. ADR-0002 records it as a bounded exception; freelancermap stays CAUTION.
