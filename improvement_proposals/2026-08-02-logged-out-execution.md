# Improvement Proposal: Logged-Out Service Execution

## Problem

The verified Windows task uses `Interactive` logon because the SMTP secret is
protected with user-bound DPAPI. It runs hourly while the Windows user is signed
in and can wake the laptop, but it cannot execute after a full sign-out.

## Why it matters

A signed-out laptop creates missed report windows. `StartWhenAvailable` recovers
after the user returns, but that is delayed execution rather than continuous
hourly monitoring.

## Proposed solution

Move all API and SMTP secrets into Windows Credential Manager under a restricted
service account, then register the task with a non-interactive logon. Preserve
the current task until the service account passes the same provider, OpenAI,
artifact, and SMTP end-to-end checks.

## Expected benefit

Hourly execution independent of desktop login state, narrower credential
ownership, and fewer missed runs.

## Estimated implementation effort

Medium: 1-2 engineering days, including account policy and DPAPI migration.

## Required APIs, software, or infrastructure

- Restricted Windows service account with Task Scheduler logon permission.
- Windows Credential Manager or an equivalent local secret vault.
- Failure alerting independent of the report email channel.

## Priority

High
