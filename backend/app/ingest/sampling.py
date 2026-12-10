"""Uniform random sampling of a stream of rows (SRS 6.1: tables above 1,000,000 rows).

Every row gets a random key in [0, 1) and the sample is the `k` rows with the smallest keys. That is a
uniform sample without replacement, and it can be built while reading the file in chunks:

* memory stays at about `k` rows plus one chunk;
* once the reservoir is full only rows whose key is below the current largest key can enter it, and
  that becomes rarer the longer the stream is, so almost nothing is copied;
* keys come from one seeded generator and are drawn in row order, so the sample does not depend on the
  chunk size, and the same file always gives the same sample;
* the sample is returned in the original row order.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


class ReservoirSampler:
    def __init__(self, k: int, seed: int = 0) -> None:
        if k < 1:
            raise ValueError("the sample size must be at least 1")
        self.k = k
        self.total = 0                                  # rows seen so far
        self._rng = np.random.default_rng(seed)
        self._pieces: list[pd.DataFrame] = []           # before the reservoir exists: rows, in order
        self._held = 0
        self._frame: pd.DataFrame | None = None         # the reservoir
        self._keys: np.ndarray | None = None
        self._positions: np.ndarray | None = None       # original row number of every reservoir row
        self._threshold = 1.0                           # the largest key in the reservoir

    @property
    def sampled(self) -> bool:
        return self.total > self.k

    def add(self, chunk: pd.DataFrame) -> None:
        n = len(chunk)
        if n == 0:
            return
        start = self.total
        self.total += n

        if self._frame is None:
            self._pieces.append(chunk)
            self._held += n
            if self._held > self.k:
                self._start_reservoir()
            return

        keys = self._rng.random(n)
        entering = keys < self._threshold
        if entering.any():
            self._merge(chunk[entering], keys[entering], np.arange(start, start + n)[entering])

    # ------------------------------------------------------------------
    def _start_reservoir(self) -> None:
        frame = pd.concat(self._pieces, ignore_index=True, sort=False)
        self._pieces = []
        keys = self._rng.random(len(frame))
        positions = np.arange(len(frame))
        self._frame, self._keys, self._positions = frame, keys, positions
        self._shrink()

    def _merge(self, rows: pd.DataFrame, keys: np.ndarray, positions: np.ndarray) -> None:
        self._frame = pd.concat([self._frame, rows], ignore_index=True, sort=False)
        self._keys = np.concatenate([self._keys, keys])
        self._positions = np.concatenate([self._positions, positions])
        self._shrink()

    def _shrink(self) -> None:
        if len(self._keys) > self.k:
            keep = np.argpartition(self._keys, self.k - 1)[: self.k]
            self._frame = self._frame.iloc[keep].reset_index(drop=True)
            self._keys, self._positions = self._keys[keep], self._positions[keep]
        self._threshold = float(self._keys.max())

    # ------------------------------------------------------------------
    def result(self, columns: list[str] | None = None) -> pd.DataFrame:
        """The rows kept, in their original order. `columns` is used when no row was seen."""
        if self._frame is None:
            if not self._pieces:
                return pd.DataFrame(columns=columns or [])
            return pd.concat(self._pieces, ignore_index=True, sort=False)
        order = np.argsort(self._positions, kind="stable")
        return self._frame.iloc[order].reset_index(drop=True)
