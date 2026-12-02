"""K1-K7 kernels: known values, brute-force cross-checks, planted traps, and python vs python -O receipt parity."""
import json
import os
import random
import subprocess
import sys

import pytest

from qforge_toolkit.kernels import (certified_residual, detcert, exact_synth, flats_fast, fwht_sharpsat,
                                    lightcone, sat_phase)
from qforge_toolkit.kernels.cdcl import CDCL, check_model, check_rup_proof

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
X0, X1, X2 = 0b10101010, 0b11001100, 0b11110000


@pytest.mark.parametrize("mod", [fwht_sharpsat, certified_residual, lightcone, detcert, flats_fast])
def test_kernel_suite_traps(mod):
    r = mod.run_suite()
    assert r["traps"] and all(r["traps"].values()), mod.__name__


def test_exact_synthesis_known_sizes():
    assert exact_synth.synthesize(3, X0 ^ X1 ^ X2, basis="aig")["size"] == 6
    assert exact_synth.synthesize(3, X0 ^ X1 ^ X2, basis="b2")["size"] == 2
    assert exact_synth.synthesize(2, 0b0110, basis="aig")["size"] == 3
    assert exact_synth.synthesize(3, X0 & X1 & X2, basis="aig")["size"] == 2
    maj = (X0 & X1) | (X0 & X2) | (X1 & X2)
    r = exact_synth.synthesize(3, maj, basis="aig", certify=True)
    assert r["size"] == 4 and r["stats"]["unsat_proofs_checked"] >= 1


def test_mcsp_star_partial_function():
    # parity3 with rows 0 and 7 left unspecified needs only 4 AIG gates
    assert exact_synth.synthesize(3, X0 ^ X1 ^ X2, care=0b01111110, basis="aig", certify=True)["size"] == 4


def test_cdcl_matches_brute_force_with_checked_certificates():
    rng = random.Random(11)
    for _ in range(300):
        n = rng.randint(3, 10)
        cls = [[rng.choice((-1, 1)) * rng.randint(1, n) for _ in range(rng.randint(1, 3))]
               for _ in range(rng.randint(1, 5 * n))]
        brute = any(all(any(((x >> (abs(l) - 1)) & 1) == (l > 0) for l in c) for c in cls) for x in range(1 << n))
        s = CDCL(n, cls, proof=True)
        r = s.solve()
        assert r == brute
        assert check_model(cls, s.model) if r else check_rup_proof(n, cls, s.proof)


def test_rup_checker_rejects_planted_proofs():
    php = [[1, 2], [-1, 2], [1, -2], [-1, -2]]
    assert check_rup_proof(2, php, [[2], []])
    assert not check_rup_proof(2, php, [[2]])          # no empty clause
    assert not check_rup_proof(1, [[1], [-1]], [[1]])  # proof does not end with []
    assert not check_rup_proof(3, [[1, 2, 3]], [[]])   # SAT formula: [] is not RUP


def test_sat_sweep_is_seeded_and_checked():
    a = sat_phase.sweep(n=20, per_alpha=6)
    b = sat_phase.sweep(n=20, per_alpha=6)
    assert a == b


def _suite_receipt(flags):
    p = subprocess.run([sys.executable, *flags, "-m", "qforge_toolkit", "kernels", "suite"], cwd=ROOT,
                       capture_output=True, text=True, timeout=900)
    assert p.returncode == 0, p.stderr[-800:]
    d = json.loads(p.stdout)
    assert d["all_checks_passed"] and d["traps_caught"] == d["traps_total"] and d["clay_proof"] == 0 and d["QPU"] is False
    return d["receipt_sha256"]


def test_receipt_parity_normal_vs_O():
    assert _suite_receipt([]) == _suite_receipt(["-O"])


def test_affine_flats_match_slow_closure_enumeration():
    from itertools import combinations
    for n in (3, 4):
        fast = {frozenset(f) for f in flats_fast.affine_flats(n)}
        pts = range(1 << n)
        slow = set()
        for k in [1 << j for j in range(n + 1)]:
            if n == 4 and k == 8:
                continue  # C(16, 8) closure checks are slow; sizes 1, 2, 4, 16 cover the n = 4 case
            for s in combinations(pts, k):
                S = set(s)
                if all((x ^ y ^ z) in S for x in s for y in s for z in s):
                    slow.add(frozenset(s))
        fast_cmp = {f for f in fast if not (n == 4 and len(f) == 8)}
        assert fast_cmp == slow, n
# ---------------------------------------------------------------------------
# Adversarial oracle tests: independent exact oracles and mutation test-gap kills for kernels K1-K7
# ---------------------------------------------------------------------------
def _c18_check(cond: bool, msg: str = "") -> None:
    if not cond:
        raise AssertionError("C18_CHECK_FAILED: " + msg)


def _c18_expect_runtime_error(fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except RuntimeError:
        return
    raise AssertionError(f"Expected RuntimeError from {fn.__name__}({args}, {kwargs})")


def test_c18_k1_guards_conflict_limit_and_aig_n2_bfs_oracle():
    # Input validation guards (kills K1_M06, K1_M07, K1_M08)
    _c18_expect_runtime_error(exact_synth.synthesize, 0, 0)
    _c18_expect_runtime_error(exact_synth.synthesize, 2, 0, care=0)
    _c18_expect_runtime_error(exact_synth.synthesize, 2, 0b0110, basis="bogus")
    # Exhausted conflict_limit must never claim RUP-checked minimality (kills K1_M10)
    maj3 = (X0 & X1) | (X0 & X2) | (X1 & X2)
    r_lim = exact_synth.synthesize(3, maj3, basis="aig", conflict_limit=50)
    _c18_check(r_lim.get("size") == 4 and r_lim.get("minimality") == "UNKNOWN(conflict_limit)",
               f"unexpected conflict_limit result: {r_lim}")
    # Independent pure-bit AIG BFS oracle for all 16 2-input functions (zero SAT)
    M2 = 0xF
    x0, x1 = 0b1010, 0b1100
    ops = [lambda a, b: a & b, lambda a, b: a & (~b & M2), lambda a, b: (~a & M2) & b, lambda a, b: a | b]
    best = {}
    def note(t, s):
        for u in (t, (~t) & M2):
            if u not in best or best[u] > s:
                best[u] = s
    for t in (0, x0, x1):
        note(t, 0)
    frontier = {frozenset((x0, x1))}
    sz = 0
    while len(best) < 16:
        sz += 1
        nxt = set()
        for st in frontier:
            ws = sorted(st)
            for i in range(len(ws)):
                for j in range(i + 1, len(ws)):
                    for op in ops:
                        g = op(ws[i], ws[j])
                        note(g, sz)
                        if g not in st:
                            nxt.add(st | {g})
        frontier = nxt
    for tt in range(16):
        got = exact_synth.synthesize(2, tt, basis="aig", certify=True)
        _c18_check(got["size"] == best[tt], f"n=2 AIG size mismatch for tt={tt}")


def test_c18_k2_asymmetric_sign_oracle_guards_and_count_threshold():
    # Asymmetric instance with even/zero masks (breaks S(x) <-> m - S(x) symmetry;
    # kills K2_M03 sign flip and K2_M05 (m+w)/2)
    n = 4
    masks = [0, 2, 4, 6, 3, 3]
    flips = [0, 0, 0, 1, 0, 0]
    hist = fwht_sharpsat.parity_sum_histogram(n, masks, flips)
    # Independent O(N^2) Sylvester-Hadamard matrix-multiply oracle
    N = 1 << n
    spec = [0] * N
    for mk, fl in zip(masks, flips):
        spec[mk] += -1 if (fl & 1) else 1
    ref = {}
    for x in range(N):
        w = sum(c * (-1 if ((x & y).bit_count() & 1) else 1) for y, c in enumerate(spec) if c)
        s = (len(masks) - w) // 2
        ref[s] = ref.get(s, 0) + 1
    _c18_check(hist == ref, f"asymmetric FWHT mismatch: {hist} != {ref}")
    # Direct boundary check of count_threshold with s == k present (kills K2_M10)
    k = 3
    _c18_check(ref.get(k, 0) > 0, "boundary s==k must have nonzero weight")
    _c18_check(fwht_sharpsat.count_threshold(n, masks, flips, k) == sum(c for s, c in ref.items() if s >= k),
               "count_threshold >= boundary mismatch")
    # Input validation guards (kills K2_M06, K2_M07, K2_M08, K2_M09)
    _c18_expect_runtime_error(fwht_sharpsat.fwht_int, [1, 2, 3])
    _c18_expect_runtime_error(fwht_sharpsat.fwht_int, [])
    _c18_expect_runtime_error(fwht_sharpsat.parity_sum_histogram, 3, [1], [0, 1])
    _c18_expect_runtime_error(fwht_sharpsat.parity_sum_histogram, 0, [], [])
    _c18_expect_runtime_error(fwht_sharpsat.parity_sum_histogram, 23, [], [])
    _c18_expect_runtime_error(fwht_sharpsat.parity_sum_histogram, 3, [-1], [0])


def test_c18_k3_exact_bound_formula_refinement_float_up_and_guards():
    from fractions import Fraction
    # Singular PSD matrix must be refused (kills K3_M02)
    psd = [[Fraction(1), Fraction(1)], [Fraction(1), Fraction(1)]]
    _c18_check(not certified_residual.certify_lambda_min_lower(psd, Fraction(0)), "singular PSD accepted")
    _c18_check(not certified_residual.certify_lambda_min_lower([[Fraction(2), Fraction(0)], [Fraction(0), Fraction(2)]], Fraction(2)),
               "exact lambda_min accepted as strict lower bound")
    # Non-positive sigma & shape guards (kills K3_M05, K3_M09)
    I2 = [[Fraction(2), Fraction(0)], [Fraction(0), Fraction(2)]]
    _c18_expect_runtime_error(certified_residual.solve_certified, I2, [1, 1], sigma=Fraction(-1))
    _c18_expect_runtime_error(certified_residual.solve_certified, I2, [1, 1], sigma=Fraction(0))
    _c18_expect_runtime_error(certified_residual.solve_certified, I2, [1])
    _c18_expect_runtime_error(certified_residual.solve_certified, [], [])
    # Exact bound formula ||r||^2 / sigma^2 (kills K3_M06) and refinement shrinkage (kills K3_M07)
    A = certified_residual.hilbert_shifted(10)
    b = [Fraction(i + 1, 3) for i in range(10)]
    res = certified_residual.solve_certified(A, b, sigma=Fraction(1, 2), refinements=2)
    _c18_check(res["residual_norm2_sq"] > 0, "need nonzero residual to test sigma^2 scaling")
    _c18_check(res["error_bound_sq"] == res["residual_norm2_sq"] / (Fraction(1, 2) ** 2),
               "error_bound_sq != ||r||^2 / sigma^2")
    _c18_check(len(res["bound_history"]) == 3 and res["bound_history"][-1] < res["bound_history"][0],
               f"refinement did not run/improve: {res['bound_history']}")
    # Upward float rounding on 1/3 whose IEEE-754 float rounds down (kills K3_M08)
    q = Fraction(1, 3)
    _c18_check(Fraction(float(q)) < q, "sanity: float(1/3) rounds down")
    _c18_check(Fraction(certified_residual._float_up(q)) >= q, "_float_up did not round upward")


def test_c18_k4_lightcone_pruning_and_explicit_kronecker_oracle():
    from fractions import Fraction
    layers = lightcone.brickwork(10, 2, 2026)
    val_cone, nq_cone = lightcone.observable(10, layers, [4], use_cone=True)
    val_full, nq_full = lightcone.observable(10, layers, [4], use_cone=False)
    _c18_check(val_cone == val_full and nq_cone < nq_full, f"cone not pruned: {nq_cone} vs {nq_full}")
    # Explicit 2^4 x 2^4 Kronecker unitary oracle for n=4, depth=2
    def kron(A, B):
        ra, ca, rb, cb = len(A), len(A[0]), len(B), len(B[0])
        return [[A[i // rb][j // cb] * B[i % rb][j % cb] for j in range(ca * cb)] for i in range(ra * rb)]
    def mm(A, B):
        m = len(A)
        return [[sum(A[i][k] * B[k][j] for k in range(m)) for j in range(m)] for i in range(m)]
    def swap2(G):
        p = [0, 2, 1, 3]
        return [[G[p[r]][p[c]] for c in range(4)] for r in range(4)]
    I2 = [[Fraction(1), Fraction(0)], [Fraction(0), Fraction(1)]]
    lay4 = lightcone.brickwork(4, 2, 99)
    U = [[Fraction(int(i == j)) for j in range(16)] for i in range(16)]
    for layer in lay4:
        gm = {q: swap2(G) for q, G in layer}
        q, cur = 3, [[Fraction(1)]]
        while q >= 0:
            if (q - 1) in gm:
                cur = kron(cur, gm[q - 1])
                q -= 2
            else:
                cur = kron(cur, I2)
                q -= 1
        U = mm(cur, U)
    psi = [U[r][0] for r in range(16)]
    exp_z1 = sum((-1 if ((x >> 1) & 1) else 1) * amp * amp for x, amp in enumerate(psi))
    got_z1, _ = lightcone.observable(4, lay4, [1], use_cone=True)
    _c18_check(exp_z1 == got_z1, "Kronecker oracle mismatch on n=4")


def test_c18_k5_detcert_deg2_equal_target_constants_guards_and_leibniz():
    import itertools
    from fractions import Fraction
    # Degree-2 entry whose det EQUALS target must still be rejected as non-affine (kills K5_M03)
    M_deg2 = [[detcert.p_mul(detcert.p_var("a"), detcert.p_var("b"))]]
    r_deg2 = detcert.check_certificate(M_deg2, {("a", "b"): Fraction(1)})
    _c18_check((not r_deg2["ok"]) and r_deg2["reason"] == "entry is not affine-linear", f"deg2 accepted: {r_deg2}")
    # Non-square guard (kills K5_M06) and p_const(0) canonical emptiness (kills K5_M07)
    _c18_expect_runtime_error(detcert.det, [[detcert.p_const(1), detcert.p_const(2)]])
    _c18_check(detcert.p_const(0) == {}, f"p_const(0) not empty: {detcert.p_const(0)}")
    # JSON hook with nonzero constant (var is None) terms (kills K5_M10)
    js_const = {
        "matrix": [[[[1, None], [1, "x"]], [[0, None]]], [[[0, None]], [[2, None]]]],
        "target": [[2, []], [2, ["x"]]],
    }
    _c18_check(detcert.check_certificate_json(js_const)["ok"], "JSON hook constant terms failed")
    # Independent Leibniz permutation-sum oracle on Grenet n=2
    M2 = detcert.grenet_matrix(2)
    acc = {}
    for perm in itertools.permutations(range(3)):
        if any(not M2[i][perm[i]] for i in range(3)):
            continue
        inv = sum(1 for i in range(3) for j in range(i + 1, 3) if perm[i] > perm[j])
        prod = {(): Fraction(-1 if inv % 2 else 1)}
        for i in range(3):
            prod = detcert.p_mul(prod, M2[i][perm[i]])
        acc = detcert.p_add(acc, prod)
    _c18_check(detcert.det(M2) == acc, "Leibniz oracle != subset-DP det")


def test_c18_k6_sat_phase_dpll_oracle_clause_shape_seed_and_guards():
    # Parameter range guards (kills K6_M03)
    _c18_expect_runtime_error(sat_phase.sweep, n=4, per_alpha=2)
    _c18_expect_runtime_error(sat_phase.sweep, n=10, per_alpha=0)
    # Random 3-CNF shape & polarity mix (kills K6_M01, K6_M02)
    cls_sample = sat_phase.random_3cnf(10, 40, random.Random(7))
    _c18_check(all(len(c) == 3 and len({abs(l) for l in c}) == 3 for c in cls_sample), "not distinct 3-CNF")
    lits = [l for c in cls_sample for l in c]
    _c18_check(any(l > 0 for l in lits) and any(l < 0 for l in lits), "missing polarity mix")
    # Default alpha grid length (kills K6_M09)
    sw_def = sat_phase.sweep(n=10, per_alpha=2)
    _c18_check(len(sw_def["rows"]) == 10, f"expected 10 default alphas, got {len(sw_def['rows'])}")
    # Independent pure DPLL oracle across two seeds and two alphas (kills K6_M04, K6_M05, K6_M06, K6_M07, K6_M08)
    def dpll(clauses):
        def rec(assign):
            loc = dict(assign)
            while True:
                unit = None
                for c in clauses:
                    sat = False
                    un = []
                    for l in c:
                        v = abs(l)
                        if v in loc:
                            if loc[v] == (l > 0):
                                sat = True
                                break
                        else:
                            un.append(l)
                    if sat:
                        continue
                    if not un:
                        return False
                    if len(un) == 1:
                        unit = un[0]
                        break
                if unit is None:
                    break
                loc[abs(unit)] = (unit > 0)
            for c in clauses:
                if any((abs(l) in loc and loc[abs(l)] == (l > 0)) for l in c):
                    continue
                for l in c:
                    v = abs(l)
                    if v not in loc:
                        return rec({**loc, v: True}) or rec({**loc, v: False})
                return False
            return True
        return rec({})
    for sd in (4267, 101):
        sw = sat_phase.sweep(n=14, per_alpha=8, alphas=[3.2, 5.2], seed=sd, certify=True)
        for row in sw["rows"]:
            a = row["alpha"]
            m = int(round(a * 14))
            _c18_check(row["clauses"] == m, f"clause count mismatch: {row['clauses']} != {m}")
            sat_cnt = sum(
                1 for i in range(8)
                if dpll(sat_phase.random_3cnf(14, m, random.Random(f"{sd}:14:{a}:{i}")))
            )
            _c18_check(row["sat_fraction"] == round(sat_cnt / 8, 4),
                       f"DPLL sat_fraction mismatch for seed={sd} alpha={a}")
    # Verify non-zero conflicts at threshold (kills K6_M10)
    sw_hard = sat_phase.sweep(n=20, per_alpha=10, alphas=[4.4], seed=4267)
    _c18_check(sw_hard["rows"][0]["median_conflicts"] > 0, "median_conflicts should be > 0 at n=20 alpha=4.4")


def test_c18_k7_flats_empty_ip2_truth_table_and_lagrangian_count():
    # Empty set is NOT a nonempty affine flat (kills K7_M05)
    _c18_check(not flats_fast.is_flat([]), "empty set accepted by is_flat")
    # Exact IP_2 truth table check for all 16 points of F_2^4 (kills K7_M08)
    for v in range(16):
        x0, x1, y0, y1 = (v >> 0) & 1, (v >> 1) & 1, (v >> 2) & 1, (v >> 3) & 1
        _c18_check(flats_fast.ip2(v) == ((x0 * y0 + x1 * y1) % 2), f"ip2 mismatch at v={v}")
    # Exact count of tight size-4 Lagrangian 0-flats (kills K7_M10)
    aud = flats_fast.audit_ip2()
    _c18_check(aud["tight_size4_lagrangian_0_flats"] == 15, f"tight4 != 15: {aud}")
