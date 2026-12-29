"""Fast stage-by-stage column calculation, used only to give IDAES a start point.

Raoult's law with energy balances, solved by the bubble-point method (Wang and Henke, 1966)
with numpy, and then by Newton's method on all stages together, which also takes the column to
purity or duty specifications. For a case with PROPERTIES IDEAL it is nearly the answer already, for PENG-ROB it
is close. The results that PyNOTES reports always come from IDAES.
"""
import math

import numpy as np
from scipy.linalg import solve_banded
from scipy.optimize import least_squares

R = 8.314462618


class StageColumn:
    """One feed, a condenser as stage 1 and a reboiler as the last stage.

    Args:
        data (List): component_data of each component
        F, z, h_feed: Feed in kmol/hr, its mole fractions, its enthalpy in J/mol
        pressures (Array): Pa of each stage
        feed_stage (Int): Counted from 1
        total (Boolean): Total condenser, otherwise the product is vapour
    """
    def __init__(self, data, F, z, h_feed, pressures, feed_stage, total=True):
        self.F, self.z, self.h_feed = F, np.array(z, float), h_feed
        self.P, self.n = np.array(pressures, float), len(pressures)
        self.feed, self.total = feed_stage - 1, total
        self.psat = np.array([d["psat"] for d in data]).T
        self.cp = np.array([d["cp_gas"] for d in data]).T
        self.hf = np.array([d["hf_gas"] for d in data])
        self.hv = np.array([d["hvap"][1:] for d in data]).T
        self.Tc = np.array([d["Tc"] for d in data])

    def pressure(self, T):
        """Vapour pressure and its derivative; a row for each temperature."""
        c1, c2, c3, c4, c5 = self.psat
        T = np.atleast_1d(T)[:, None]
        p = np.exp(np.clip(c1 + c2 / T + c3 * np.log(T) + c4 * T**c5, -50, 40))
        return p, p * (-c2 / T**2 + c3 / T + c4 * c5 * T ** (c5 - 1))

    def bubble(self, x, P, T):
        for _ in range(50):
            p, dp = self.pressure(T)
            total = (x * p).sum(axis=1)
            step = np.log(total / P) * total / (x * dp).sum(axis=1)
            T = np.clip(T - np.clip(step, -30, 30), 120, 900)
            if np.abs(step).max() < 1e-6:
                break
        return T

    def enthalpies(self, T):
        T = np.asarray(T)[:, None]
        gas = self.hf + R * sum(a * (T**i - 298.15**i) / i for i, a in enumerate(self.cp, 1))
        Tr = np.minimum(T / self.Tc, 0.9999)
        c1, c2, c3, c4 = self.hv
        return gas, gas - c1 * (1 - Tr) ** (c2 + c3 * Tr + c4 * Tr**2)

    def solve(self, D, RR, T=None, turns=300):
        """Profiles at a distillate (kmol/hr) and a reflux ratio."""
        n, F, P = self.n, self.F, self.P
        above = np.where(np.arange(n) >= self.feed, F, 0.0)
        U = np.zeros(n)
        U[0] = D if self.total else 0
        V = np.full(n, (RR + 1) * D)
        V[0] = 0 if self.total else D
        if T is None:
            middle = self.bubble(self.z[None, :], P[self.feed:self.feed + 1], np.array([350.0]))[0]
            T = np.linspace(middle - 10, middle + 10, n)
        for turn in range(turns):
            L = np.append(V[1:] - D + above[:-1], F - D)
            K = self.pressure(T)[0] / P[:, None]
            x = self._components(L, U, V, K)
            x = np.clip(x, 1e-14, None)
            x /= x.sum(axis=1, keepdims=True)
            new = self.bubble(x, P, T)
            change = np.abs(new - T).max()
            T = new if turn > 3 else (T + new) / 2
            K = self.pressure(T)[0] / P[:, None]
            y = x * K
            y /= y.sum(axis=1, keepdims=True)
            gas, liquid = self.enthalpies(T)
            HV, HL = (y * gas).sum(axis=1), (x * liquid).sum(axis=1)
            h_top = HL[0] if self.total else HV[0]
            Qc = V[1] * HV[1] - RR * D * HL[0] - D * h_top
            i = np.arange(1, n - 1)
            flow = ((above[i] - D) * HL[i] + D * h_top + Qc - above[i] * self.h_feed) / (
                HV[i + 1] - HL[i])
            flow = np.maximum(flow, np.maximum(0.02 * D, D - above[i] + 0.02 * D))
            change += np.abs(flow / V[2:] - 1).max()
            V[2:] = flow if turn > 3 else (V[2:] + flow) / 2
            if change < 1e-5:
                break
        return self._profile(D, RR, T, V, x, change)

    def _profile(self, D, RR, T, V, x, change):
        F = self.F
        above = np.where(np.arange(self.n) >= self.feed, F, 0.0)
        U = np.zeros(self.n)
        U[0] = D if self.total else 0
        x = x / x.sum(axis=1, keepdims=True)
        y = x * self.pressure(T)[0] / self.P[:, None]
        y /= y.sum(axis=1, keepdims=True)
        gas, liquid = self.enthalpies(T)
        HV, HL = (y * gas).sum(axis=1), (x * liquid).sum(axis=1)
        h_top = HL[0] if self.total else HV[0]
        Qc = V[1] * HV[1] - RR * D * HL[0] - D * h_top
        L = np.append(V[1:] - D + above[:-1], F - D)
        Qr = D * h_top + (F - D) * HL[-1] + Qc - F * self.h_feed
        top = x[0] if self.total else y[0]
        return {"T": T, "L": L, "U": U, "V": V, "x": x, "y": y, "change": change,
                "MOLE-RR": RR, "MOLE-D": D, "MOLE-B": F - D, "D:F": D / F,
                "MOLE-BR": V[-1] / (F - D), "Q1": -Qc / 3600, "QN": Qr / 3600,
                "MOLE-FRAC-D": top, "MOLE-FRAC-B": x[-1], "RECOV-D": D * top / (F * self.z)}

    @staticmethod
    def _off(s, targets):
        """How far a profile is from the targets, in comparable numbers."""
        out = []
        for name, j, target in targets:
            got = s[name] if j is None else s[name][j]
            if j is None:
                out.append(got / target - 1 if target else got / 1000)
            else:   # log odds, so that 0.999 and 0.9999 are far apart
                got = min(max(got, 1e-12), 1 - 1e-12)
                out.append(math.log(got / (1 - got)) - math.log(target / (1 - target)))
        return out

    def newton(self, profile, targets, turns=40):
        """All equations of all stages at once. Unknown are ln x, T/100 and ln V of each stage,
        and the distillate and the reflux ratio. Returns None if it does not converge."""
        n, c, F, P = self.n, len(self.z), self.F, self.P
        above = np.where(np.arange(n) >= self.feed, F, 0.0)
        width, size = c + 2, n * (c + 2) + 2

        def unpack(u):
            w = u[:-2].reshape(n, width)
            D, RR = F / (1 + math.exp(-u[-2])), math.exp(u[-1])
            V = np.exp(w[:, c + 1])
            V[0], V[1] = (0 if self.total else D), (RR + 1) * D
            return D, RR, w[:, c] * 100, V, np.exp(w[:, :c])

        def residual(u):
            D, RR, T, V, x = unpack(u)
            U = np.zeros(n)
            U[0] = D if self.total else 0
            L = np.append(V[1:] - D + above[:-1], F - D)
            y = x * self.pressure(T)[0] / P[:, None]
            gas, liquid = self.enthalpies(T)
            HV, HL = (y * gas).sum(axis=1), (x * liquid).sum(axis=1)
            out = np.zeros((n, width))
            gone = (L + U)[:, None] * x + V[:, None] * y
            come = np.zeros((n, c))
            come[1:] += L[:-1, None] * x[:-1]
            come[:-1] += V[1:, None] * y[1:]
            come[self.feed] += F * self.z
            out[:, :c] = (come - gone) / (gone + 1e-9 * F)
            out[:, c] = y.sum(axis=1) - 1
            i = np.arange(1, n - 1)
            heat = L[i - 1] * HL[i - 1] + V[i + 1] * HV[i + 1] - L[i] * HL[i] - V[i] * HV[i]
            heat[self.feed - 1] += F * self.h_feed
            out[2:, c + 1] = heat / (3e4 * F)
            out[:2, c + 1] = u[:-2].reshape(n, width)[:2, c + 1]   # V of 1 and 2 is no unknown
            return np.append(out.ravel(), self._off(self._profile(D, RR, T, V, x, 0), targets))

        def slopes(u, r):
            J, h = np.zeros((size, size)), 1e-7
            stage = np.repeat(np.arange(n), width)
            for k in range(5 * width):   # stages five apart do not share an equation
                columns = np.arange(k, size - 2, 5 * width)
                step = u.copy()
                step[columns] += h
                change = (residual(step) - r) / h
                for column in columns:
                    rows = np.flatnonzero(np.abs(stage - column // width) <= 2)
                    J[rows, column] = change[rows]
            local = [i for i in range(size - 2) if i // width in (0, 1, n - 2, n - 1)]
            for column in local + [size - 2, size - 1]:   # these reach the targets
                step = u.copy()
                step[column] += h
                J[:, column] = (residual(step) - r) / h
            return J

        x = np.clip(profile["x"], 1e-14, None)
        D, V = profile["MOLE-D"], np.clip(profile["V"], 1e-6 * F, None)
        V[:2] = 1
        u = np.append(np.column_stack([np.log(x), profile["T"] / 100, np.log(V)]).ravel(),
                      [math.log(D / (F - D)), math.log(profile["MOLE-RR"])])
        most = np.append(np.tile([2.0] * c + [0.15, 0.5], n), [0.5, 0.5])
        with np.errstate(all="ignore"):
            r = residual(u)
            for _ in range(turns):
                try:
                    step = np.linalg.solve(slopes(u, r), -r)
                except np.linalg.LinAlgError:
                    return None
                size_step = np.abs(step / most).max()
                if not np.isfinite(size_step):
                    return None
                step /= max(size_step, 1)
                for part in (1, 0.5, 0.25, 0.1, 0.03):
                    try:
                        new = residual(u + part * step)
                    except (OverflowError, ValueError, ZeroDivisionError):
                        continue
                    if np.linalg.norm(new) < np.linalg.norm(r):
                        break
                else:
                    return None
                u, r = u + part * step, new
                if np.abs(r).max() < 1e-7:
                    return self._profile(*unpack(u), 0.0)
        return None

    def _components(self, L, U, V, K):
        """Component balances, one tridiagonal system for each component."""
        x = np.empty_like(K)
        for j in range(K.shape[1]):
            up = V * K[:, j]
            bands = np.zeros((3, self.n))
            bands[0, 1:], bands[1], bands[2, :-1] = -up[1:], L + U + up, -L[:-1]
            right = np.zeros(self.n)
            right[self.feed] = self.F * self.z[j]
            x[:, j] = solve_banded((1, 1), bands, right)
        return x

    def meet(self, targets, D, RR):
        """Distillate and reflux ratio that meet two targets, [(name, component index, value)].

        Returns:
            Dict: Profiles; "missed" tells how far the targets are off, 0 if they are met
        """
        rough = self.solve(D, RR, turns=40)
        fixed = [("MOLE-D", None, D), ("MOLE-RR", None, RR)]
        for start in (self.newton(rough, fixed), rough):
            found = start and self.newton(start, targets)
            if found:
                return {**found, "missed": 0.0}
        last = {"T": None}

        def rates(u):
            return self.F / (1 + math.exp(-u[0])), math.exp(u[1])

        def error(u):
            s = self.solve(*rates(u), T=last["T"])
            if s["change"] < 1e-3:
                last["T"] = s["T"]
            return self._off(s, targets)

        best = None
        for reflux in (RR, 5 * RR):
            fit = least_squares(
                error, [math.log(D / (self.F - D)), math.log(reflux)], diff_step=1e-3,
                max_nfev=25, ftol=1e-6, xtol=1e-6, gtol=1e-10,
                bounds=([-7, math.log(0.01)], [7, math.log(300)]))
            if best is None or fit.cost < best.cost:
                best = fit
            if best.cost < 1e-5:
                break
        profile = self.solve(*rates(best.x), T=last["T"])
        profile["missed"] = float(np.abs(best.fun).max())
        found = self.newton(profile, targets)
        return {**found, "missed": 0.0} if found else profile
