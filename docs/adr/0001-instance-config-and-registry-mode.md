# ADR 0001: instance configuration and registry mode

- Status: accepted
- Date: 2026-11-29
- Decision owner: the operator
- Related decisions: Starbase ADR 0047 (Syncthing plane ownership), Starbase ADR 0048 (the Syncthing management plane)
- Issues: #8 (C6), #9 (C7); epic https://git.gen3.dev/starbase/iac/issues/393

## Context

The blade reaches each Syncthing daemon through its REST API. Up to v0.9.0, it reads the daemon address and the API key from `SYNCTHING_URL` and `SYNCTHING_API_KEY`, or from a `SYNCTHING_INSTANCES` list. Each form puts the API key in plaintext in the MCP client config. A Syncthing API key has no read-only form: it can change the daemon.

The Starbase Syncthing plane now describes the cluster in a registry (`starbase/syncthing-registry`) and converges each node to it (Starbase ADR 0047). The registry holds no GUI address and no API key. The plane's reconciler reads the key of its own node from the daemon's `config.xml`, in a fixed lookup order.

Operator rulings in force (2026-11-29, epic https://git.gen3.dev/starbase/iac/issues/393):

- F2: every write to the cluster's intent is a registry pull request. The operator merges, and converge applies.
- F3: the blade is in scope as a standalone MCP used from Claude Code. Harness integration waits.
- F4: the management plane serves intent to the blade, long term. Until then, the blade stays live-only. A call-time fetch of the registry is the fallback.
- C6: the blade adopts the plane's key lookup. It copies the lookup order and takes no dependency on the plane package.

The blade has 38 tools. Thirteen of them write, behind the write gate. Three of these change state that the reconciler sets from the registry:

- `syncthing_accept_device` and `syncthing_accept_folder` add a device or a folder to the daemon config;
- `syncthing_set_ignores` changes the ignore patterns of one folder.

A change made with these three departs from the registry. The next converge run on that node reports it, and it may revert the change.

Three more tools touch the same surfaces, but change no state that the reconciler reads:

- `syncthing_reject_device` and `syncthing_reject_folder` delete a pending offer (`/rest/cluster/pending`);
- `syncthing_set_default_ignores` sets the daemon's default ignore patterns (`/rest/config/defaults/ignores`). The registry's `defaults.ignores` is a registry name, not this daemon setting.

The reconciler calls neither endpoint.

## Decision

1. **Instance configuration (C6, #8; built in #11, `44a95e2`).** First match wins:
   1. `SYNCTHING_INSTANCES`: each entry gives exactly one of `api_key` or `config`. A `config` entry reads the key from that file. An explicit `url` wins over the address in the file.
   2. `SYNCTHING_API_KEY` with `SYNCTHING_URL`: unchanged.
   3. The daemon's own `config.xml`, in the plane's lookup order: `$STCONFDIR`, `$STHOMEDIR`, the macOS path, then the Linux paths. `SYNCTHING_URL`, when set, replaces the GUI address. It must be loopback too: the local daemon's key never goes to another host.
   4. No file found: the old default, with a warning.
2. **The plane's address rule applies to every address read from a file, and to `SYNCTHING_URL` when the key comes from the local `config.xml`.** Only a loopback address is accepted, with a port from 1 to 65535. A remote daemon needs an explicit `url`. TLS verification is off only for a loopback TLS address read from a file, where the certificate is self-signed.
3. **The key never leaves the process.** No log line, error message, tool result or repr carries it. A test plants a key and fails on any leak. The client never follows an HTTP redirect, which would resend the key to a second host.
4. **Registry mode (C7, #9).** When `SYNCTHING_PLANE_URL` and a plane token are set, the blade reads intent from the management plane's read API (Starbase ADR 0048, decision 5). It then reports intent beside live state: the registry drift per folder and device, and the registry serial it compared against. Without them, the blade stays live-only, and every tool works as it does today.
5. **The blade never writes intent.** It opens no registry pull request and holds no registry write credential. Its only possible registry credential is the read-only fallback token of decision 8. A change of intent goes through the plane's write path or a hand-written registry pull request (F2).
6. **In registry mode, six tools refuse.** They are the three that change state the reconciler sets from the registry (accept device, accept folder, set ignores), and the three that touch the same surfaces (reject device, reject folder, set default ignores). In registry mode, membership and ignores change by one path, the registry pull request, and the refusal names it. The operational tools stay: scan, folder pause and resume, override and revert, clear errors, restart. Outside registry mode, the six tools keep the write gate they have today (`SYNCTHING_WRITE_ENABLED`, and `confirm` where it applies).
7. **The plane token is an authentik machine credential, scoped to the read API.** The blade reads it from a file named by an environment variable, or from an environment variable that a launcher sets. The MCP client config never holds the token: its `env` block is plaintext.
8. **The fallback (F4).** If the read API does not exist when C7 builds, the blade may fetch the registry file from the forge at call time, with a read-only token. This needs a registry read token on each workstation that runs the blade, so it is a fallback, not the target.

## Considered and not chosen

- **The blade imports the plane package for the key lookup.** C6 ruled it out: the blade stays installable with no plane checkout.
- **The blade reads the registry from a local clone.** The operator was not comfortable with a registry clone (2026-11-29, before the F4 ruling). A clone also goes stale between pulls, and the blade cannot tell how stale.
- **The blade computes registry drift itself from the registry and live state.** That is a second copy of the plane's computation. Starbase ruled one computation (`starbase/syncthing-plane` #6, ruling (a)). The read API serves registry drift computed once.
- **The six tools keep working in registry mode.** Each use of accept device, accept folder or set ignores departs from the registry, and the next converge run reports or reverts it. The blade would then fight the reconciler.
- **Only those three refuse in registry mode.** Reject device, reject folder and set default ignores change no state the reconciler reads. They stay refused so that registry mode has one path for membership and ignores.
- **The six tools draft a registry pull request.** The blade would then hold a registry write credential on every workstation. The plane's write path holds one, behind authentik.

## Consequences

- An entry in `SYNCTHING_INSTANCES` with neither `api_key` nor `config`, or with only an empty `api_key`, is now refused at start. Before, it started with an empty key.
- An empty `SYNCTHING_API_KEY` counts as unset.
- A `config.xml` that the blade cannot read or parse, or that gives no key, a key of an unexpected form, or a GUI address that is not loopback, is now refused at start.
- The key lookup exists in two copies: the plane and the blade. Nothing checks that they agree. A parity test against the plane README's "Secrets" section is a later item.
- Starbase ADR 0048 is accepted. Registry mode now depends on the read API (https://git.gen3.dev/starbase/iac/issues/396), and #9 stays parked until it exists.
- Decision 7 rests on Starbase ADR 0048 decision 6, which assumes that the proxy accepts a federated bearer token. Nobody has checked that yet; https://git.gen3.dev/starbase/iac/issues/396 checks it. If it fails, decision 7 reopens with ADR 0048 decision 6.
- The fallback token of decision 8 is not one of the five credential surfaces in Starbase ADR 0048 decision 9. Before C7 uses the fallback, ADR 0048 must name it.
- Decision 6 changes behaviour only in registry mode. A user who never sets the plane URL sees no change.
- The reconciler holds a new folder paused when its ignore read-back differs. `syncthing_resume_folder` can lift that hold. Before C7 builds, it decides whether resume refuses on a folder that the reconciler holds.
- `stallari-plugin.yaml` still marks `SYNCTHING_API_KEY` as required. Harness integration (F3) revisits it.

## Provenance

Operator rulings, quoted:

- F2 to F4 and C6, 2026-11-29: recorded on epic https://git.gen3.dev/starbase/iac/issues/393.
- This record, 2026-11-29, answer to the draft in #12: "blade ADR accepted". The draft's four grill questions are ruled by that answer, each as its lean:
  1. in registry mode, the six tools refuse (decision 6);
  2. folder pause and resume are operational tools and stay (decision 6);
  3. the plane token is an authentik machine credential, read from the environment or a named file (decision 7);
  4. the call-time fetch stays as the fallback (decision 8).
- The review of #12, 2026-11-29, found that three of the six tools change no state the reconciler reads. Decision 6 keeps all six refusing, for the corrected reason. The operator confirmed it: "accept, decision 6, merge blade PR #12", then "keep 6".
