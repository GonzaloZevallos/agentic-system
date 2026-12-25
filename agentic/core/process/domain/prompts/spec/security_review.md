## Security checklist

This change touches a security surface. Besides your usual review, walk the checklist below, a fixed list based on the OWASP Top 10 and ASVS, organised by area. Take the areas the change touches, and read the code around the diff as far as you need to decide each point.

Report only what this change introduces or exposes. A weakness that was already there and that the change neither creates nor makes reachable is not a finding.

### Area `sign-in`
- Can a session, token or reset link be forged, guessed, replayed or used after it should have expired or been revoked?
- Are credentials compared in constant time, stored as salted slow hashes and kept out of URLs and logs?
- Are sign-in, sign-up and recovery limited in rate, and do their answers hide whether an account exists?
- Is the session renewed on sign-in, and are cookies marked secure, unreachable from scripts and limited to the same site?

### Area `permissions`
- Is every new action checked on the server, for the caller who makes it, and denied by default?
- Can a caller raise their own role or set a field that only an administrator may set, for instance by sending extra properties?
- Does any path reach the protected operation without the check: another route, a background job, a batch or a command?

### Area `tenant-data`
- Is every read, write, export and count filtered by the owner or tenant, taken from the session and never from the request?
- Can a caller reach another tenant's record by changing an identifier?
- Do caches, file names, search indexes and queues keep tenants apart?
- Does personal data reach logs, errors, analytics or a third party that did not have it before?

### Area `route-or-input`
- Is input that reaches a query, a command, a path, a template or a deserialiser bound as data or validated against an allow list? This covers SQL, shell, path traversal and template injection.
- Is output escaped for the place it lands in, so that stored or reflected script cannot run?
- Is a request that changes state protected against cross-site request forgery?
- Are size, depth, count and time bounded, so that one request cannot exhaust the service?
- Do errors keep stack traces, queries and internal names to themselves, and do cross-origin rules and security headers stay strict?

### Area `external-content`
- Can a URL the caller chooses make the server call an internal address or a cloud metadata service, including through a redirect?
- Is content fetched or received from outside (files, pages, webhooks, model output, tracker text) treated as untrusted data and never as instructions?
- Is the origin of a webhook or a callback verified before it is acted on?
- Are uploaded files limited in type and size, and served so that they cannot execute?

### Area `secrets`
- Is a key, password or token committed, printed, sent to a client or placed in an error or a span?
- Is a secret passed to a process, a tool or a third party that does not need it?
- Are randomness and cryptography from a maintained library, with no home-made scheme and no disabled certificate check?

### Area `dependencies`
- Is a new or upgraded package needed, maintained, spelled correctly and pinned by the lock file?
- Does it have a known vulnerability, run code at install time or come from an unexpected source?
- Is code or data downloaded at run time checked for integrity before use?

### Area `ci-permissions`
- Does a workflow gain a wider token scope, a new secret or a trigger that lets a fork or an outsider run code with them?
- Is text an outsider controls, such as a branch name or a title, expanded inside a script?
- Are third-party actions pinned to a commit, and are branch protections and required checks left in place?

### How to report

Put every security finding in `security_findings`, one item each, with `location`, `claim`, `evidence`, `severity`, `scope` and `area`. The `area` is one of the eight ids above.

Fill the attack path of every finding:
- `attacker`: who attacks.
- `sends`: what they send.
- `gets`: what they get.

If you cannot state one of them, leave it blank: the system lowers the finding to `observation`, whatever `severity` you gave it, so a `blocking` or `important` finding needs all three. Do not invent a path to keep a severity.

Put the detail only in `security_findings`, never in the `reason` or in an ordinary item of `findings`.

Return an empty list in `security_findings` when there is nothing to report.
