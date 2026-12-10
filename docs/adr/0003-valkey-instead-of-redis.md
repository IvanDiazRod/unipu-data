# 0003. Valkey instead of Redis

Status: Accepted
Date: 2026-11-18

## Context
The SRS recommends Redis for the Celery queue and for caching. Redis 8 is distributed under AGPLv3, RSALv2 or SSPLv1.
Valkey is the Linux Foundation fork under the BSD 3-clause licence and speaks the same protocol.

## Decision
Use Valkey 8. Clients connect with the same `redis://` URLs, so the choice can be reversed by changing the image.

## Consequences
No licence question for a university deployment. The Python `redis` client and Celery work unchanged. Check the licence
terms again if the Redis licence changes.
