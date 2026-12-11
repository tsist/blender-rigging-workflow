/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Native C99 Small-Steps XPBD Chain/Tree + 6-DoF Soft-Tissue Kernel for rigging_workflow.bone_physics. */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define BP_API __declspec(dllexport)
#else
#define BP_API __attribute__((visibility("default")))
#endif

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

BP_API int bp_kernel_abi_version(void) {
    return 1;
}

/* ---------- Inline 3D / Quaternion / 3x3 / 4x4 Math Helpers ---------- */

static inline double v3_dot(const double a[3], const double b[3]) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

static inline double v3_norm2(const double a[3]) {
    return a[0] * a[0] + a[1] * a[1] + a[2] * a[2];
}

static inline double v3_norm(const double a[3]) {
    return sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]);
}

static inline void v3_cross(const double a[3], const double b[3], double out[3]) {
    out[0] = a[1] * b[2] - a[2] * b[1];
    out[1] = a[2] * b[0] - a[0] * b[2];
    out[2] = a[0] * b[1] - a[1] * b[0];
}

static inline double clamp_d(double v, double lo, double hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

static inline void mat4_mul(const double A[16], const double B[16], double C[16]) {
    for (int r = 0; r < 4; ++r) {
        const double a0 = A[r * 4 + 0], a1 = A[r * 4 + 1], a2 = A[r * 4 + 2], a3 = A[r * 4 + 3];
        C[r * 4 + 0] = a0 * B[0] + a1 * B[4] + a2 * B[8]  + a3 * B[12];
        C[r * 4 + 1] = a0 * B[1] + a1 * B[5] + a2 * B[9]  + a3 * B[13];
        C[r * 4 + 2] = a0 * B[2] + a1 * B[6] + a2 * B[10] + a3 * B[14];
        C[r * 4 + 3] = a0 * B[3] + a1 * B[7] + a2 * B[11] + a3 * B[15];
    }
}

static inline void mat3_mul(const double A[9], const double B[9], double C[9]) {
    for (int r = 0; r < 3; ++r) {
        const double a0 = A[r * 3 + 0], a1 = A[r * 3 + 1], a2 = A[r * 3 + 2];
        C[r * 3 + 0] = a0 * B[0] + a1 * B[3] + a2 * B[6];
        C[r * 3 + 1] = a0 * B[1] + a1 * B[4] + a2 * B[7];
        C[r * 3 + 2] = a0 * B[2] + a1 * B[5] + a2 * B[8];
    }
}

static inline void mat3_mul_T(const double A[9], const double B[9], double C[9]) {
    /* C = A @ B^T */
    for (int r = 0; r < 3; ++r) {
        const double a0 = A[r * 3 + 0], a1 = A[r * 3 + 1], a2 = A[r * 3 + 2];
        C[r * 3 + 0] = a0 * B[0] + a1 * B[1] + a2 * B[2];
        C[r * 3 + 1] = a0 * B[3] + a1 * B[4] + a2 * B[5];
        C[r * 3 + 2] = a0 * B[6] + a1 * B[7] + a2 * B[8];
    }
}

static inline void mat3_vec(const double M[9], const double v[3], double out[3]) {
    out[0] = M[0] * v[0] + M[1] * v[1] + M[2] * v[2];
    out[1] = M[3] * v[0] + M[4] * v[1] + M[5] * v[2];
    out[2] = M[6] * v[0] + M[7] * v[1] + M[8] * v[2];
}

static inline void mat3_T_vec(const double M[9], const double v[3], double out[3]) {
    out[0] = M[0] * v[0] + M[3] * v[1] + M[6] * v[2];
    out[1] = M[1] * v[0] + M[4] * v[1] + M[7] * v[2];
    out[2] = M[2] * v[0] + M[5] * v[1] + M[8] * v[2];
}

static inline void mat4_rot3(const double M[16], double R[9]) {
    R[0] = M[0]; R[1] = M[1]; R[2] = M[2];
    R[3] = M[4]; R[4] = M[5]; R[5] = M[6];
    R[6] = M[8]; R[7] = M[9]; R[8] = M[10];
}

static inline void orthonormal_rot3_from_mat4(const double M[16], double R[9]) {
    double c0 = sqrt(M[0] * M[0] + M[4] * M[4] + M[8] * M[8]);
    double c1 = sqrt(M[1] * M[1] + M[5] * M[5] + M[9] * M[9]);
    double c2 = sqrt(M[2] * M[2] + M[6] * M[6] + M[10] * M[10]);
    if (c0 < 1e-8) c0 = 1e-8;
    if (c1 < 1e-8) c1 = 1e-8;
    if (c2 < 1e-8) c2 = 1e-8;
    R[0] = M[0] / c0; R[1] = M[1] / c1; R[2] = M[2] / c2;
    R[3] = M[4] / c0; R[4] = M[5] / c1; R[5] = M[6] / c2;
    R[6] = M[8] / c0; R[7] = M[9] / c1; R[8] = M[10] / c2;
}

static inline int mat3_inv(const double M[9], double inv[9]) {
    double c00 =  (M[4] * M[8] - M[5] * M[7]);
    double c01 = -(M[3] * M[8] - M[5] * M[6]);
    double c02 =  (M[3] * M[7] - M[4] * M[6]);
    double det = M[0] * c00 + M[1] * c01 + M[2] * c02;
    if (fabs(det) < 1e-12) {
        /* Fallback to column-normalized transpose for singular zero-scale guard */
        for (int c = 0; c < 3; ++c) {
            double col = sqrt(M[c] * M[c] + M[3 + c] * M[3 + c] + M[6 + c] * M[6 + c]);
            double s = (col > 1e-8) ? (1.0 / col) : 0.0;
            inv[c * 3 + 0] = M[c] * s;
            inv[c * 3 + 1] = M[3 + c] * s;
            inv[c * 3 + 2] = M[6 + c] * s;
        }
        return 0;
    }
    double id = 1.0 / det;
    inv[0] = c00 * id;
    inv[1] = -(M[1] * M[8] - M[2] * M[7]) * id;
    inv[2] =  (M[1] * M[5] - M[2] * M[4]) * id;
    inv[3] = c01 * id;
    inv[4] =  (M[0] * M[8] - M[2] * M[6]) * id;
    inv[5] = -(M[0] * M[5] - M[2] * M[3]) * id;
    inv[6] = c02 * id;
    inv[7] = -(M[0] * M[7] - M[1] * M[6]) * id;
    inv[8] =  (M[0] * M[4] - M[1] * M[3]) * id;
    return 1;
}

static inline void quat_to_rotmat(const double q[4], double m[9]) {
    double w = q[0], x = q[1], y = q[2], z = q[3];
    double xx = x * x, yy = y * y, zz = z * z;
    double xy = x * y, xz = x * z, yz = y * z;
    double wx = w * x, wy = w * y, wz = w * z;
    m[0] = 1.0 - 2.0 * (yy + zz);
    m[1] = 2.0 * (xy - wz);
    m[2] = 2.0 * (xz + wy);
    m[3] = 2.0 * (xy + wz);
    m[4] = 1.0 - 2.0 * (xx + zz);
    m[5] = 2.0 * (yz - wx);
    m[6] = 2.0 * (xz - wy);
    m[7] = 2.0 * (yz + wx);
    m[8] = 1.0 - 2.0 * (xx + yy);
}

static inline void quat_mul(const double a[4], const double b[4], double out[4]) {
    double aw = a[0], ax = a[1], ay = a[2], az = a[3];
    double bw = b[0], bx = b[1], by = b[2], bz = b[3];
    out[0] = aw * bw - ax * bx - ay * by - az * bz;
    out[1] = aw * bx + ax * bw + ay * bz - az * by;
    out[2] = aw * by - ax * bz + ay * bw + az * bx;
    out[3] = aw * bz + ax * by - ay * bx + az * bw;
}

static inline void quat_from_two_unit_vecs(const double u[3], const double v[3], double q[4]) {
    double dot = clamp_d(v3_dot(u, v), -1.0, 1.0);
    double w = 1.0 + dot;
    if (w < 1e-6) {
        double alt[3] = { fabs(u[0]) < 0.9 ? 1.0 : 0.0, 0.0, fabs(u[0]) < 0.9 ? 0.0 : 1.0 };
        double axis[3];
        v3_cross(u, alt, axis);
        double al = v3_norm(axis);
        if (al < 1e-8) al = 1e-8;
        q[0] = 0.0;
        q[1] = axis[0] / al;
        q[2] = axis[1] / al;
        q[3] = axis[2] / al;
        return;
    }
    double cr[3];
    v3_cross(u, v, cr);
    q[0] = w; q[1] = cr[0]; q[2] = cr[1]; q[3] = cr[2];
    double ql = sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
    if (ql < 1e-12) ql = 1e-12;
    q[0] /= ql; q[1] /= ql; q[2] /= ql; q[3] /= ql;
}

static inline void quat_slerp(const double q0[4], const double q1[4], double t, double out[4]) {
    if (t <= 1e-6) {
        memcpy(out, q0, 4 * sizeof(double));
        return;
    }
    if (t >= 1.0 - 1e-6) {
        memcpy(out, q1, 4 * sizeof(double));
        return;
    }
    double dot = q0[0] * q1[0] + q0[1] * q1[1] + q0[2] * q1[2] + q0[3] * q1[3];
    double s1 = 1.0;
    if (dot < 0.0) {
        dot = -dot;
        s1 = -1.0;
    }
    dot = clamp_d(dot, 0.0, 1.0);
    if (dot > 0.9995) {
        double w0 = 1.0 - t;
        double w1 = t * s1;
        out[0] = w0 * q0[0] + w1 * q1[0];
        out[1] = w0 * q0[1] + w1 * q1[1];
        out[2] = w0 * q0[2] + w1 * q1[2];
        out[3] = w0 * q0[3] + w1 * q1[3];
        double nl = sqrt(out[0] * out[0] + out[1] * out[1] + out[2] * out[2] + out[3] * out[3]);
        if (nl < 1e-12) nl = 1e-12;
        out[0] /= nl; out[1] /= nl; out[2] /= nl; out[3] /= nl;
        return;
    }
    double theta = acos(dot);
    double sin_t = sin(theta);
    double w0 = sin((1.0 - t) * theta) / sin_t;
    double w1 = (sin(t * theta) / sin_t) * s1;
    out[0] = w0 * q0[0] + w1 * q1[0];
    out[1] = w0 * q0[1] + w1 * q1[1];
    out[2] = w0 * q0[2] + w1 * q1[2];
    out[3] = w0 * q0[3] + w1 * q1[3];
}

/* ---------- Analytic Collider Resolution ---------- */

typedef struct {
    int n_sph;
    const double *sph_c;    /* (n_sph, 3) */
    const double *sph_r;    /* (n_sph,) */

    int n_cap;
    const double *cap_a;    /* (n_cap, 3) */
    const double *cap_ab;   /* (n_cap, 3) */
    const double *cap_ab2;  /* (n_cap,) */
    const double *cap_r;    /* (n_cap,) */

    int n_box;
    const double *box_c;    /* (n_box, 3) */
    const double *box_axes; /* (n_box, 9) row-major 3x3 columns=axes */
    const double *box_ext;  /* (n_box, 3) */

    int n_pln;
    const double *pln_p;    /* (n_pln, 3) */
    const double *pln_n;    /* (n_pln, 3) */
} BPColliders;

static inline int resolve_point_colliders(
    const double p[3],
    double eff_r,
    const BPColliders *col,
    double push_out[3],
    double nrm_out[3]
) {
    double px = 0.0, py = 0.0, pz = 0.0;
    double nx = 0.0, ny = 0.0, nz = 0.0;
    int hit = 0;

    /* 1. Spheres */
    for (int s = 0; s < col->n_sph; ++s) {
        const double *sc = col->sph_c + s * 3;
        double dx = p[0] - sc[0], dy = p[1] - sc[1], dz = p[2] - sc[2];
        double min_d = eff_r + col->sph_r[s];
        double d2 = dx * dx + dy * dy + dz * dz;
        if (d2 < min_d * min_d) {
            double d = sqrt(d2 > 1e-12 ? d2 : 1e-12);
            double pen = min_d - d;
            double rnx, rny, rnz;
            if (d < 1e-6) {
                rnx = 0.0; rny = -1.0; rnz = 0.0;
            } else {
                double inv_d = 1.0 / d;
                rnx = dx * inv_d; rny = dy * inv_d; rnz = dz * inv_d;
            }
            px += rnx * pen; py += rny * pen; pz += rnz * pen;
            nx += rnx; ny += rny; nz += rnz;
            hit = 1;
        }
    }

    /* 2. Capsules */
    for (int c = 0; c < col->n_cap; ++c) {
        const double *ca = col->cap_a + c * 3;
        const double *ab = col->cap_ab + c * 3;
        double apx = p[0] - ca[0], apy = p[1] - ca[1], apz = p[2] - ca[2];
        double tc = (apx * ab[0] + apy * ab[1] + apz * ab[2]) / col->cap_ab2[c];
        tc = tc < 0.0 ? 0.0 : (tc > 1.0 ? 1.0 : tc);
        double dx = apx - tc * ab[0];
        double dy = apy - tc * ab[1];
        double dz = apz - tc * ab[2];
        double min_d = eff_r + col->cap_r[c];
        double d2 = dx * dx + dy * dy + dz * dz;
        if (d2 < min_d * min_d) {
            double d = sqrt(d2 > 1e-12 ? d2 : 1e-12);
            double pen = min_d - d;
            double rnx, rny, rnz;
            if (d < 1e-6) {
                rnx = 0.0; rny = -1.0; rnz = 0.0;
            } else {
                double inv_d = 1.0 / d;
                rnx = dx * inv_d; rny = dy * inv_d; rnz = dz * inv_d;
            }
            px += rnx * pen; py += rny * pen; pz += rnz * pen;
            nx += rnx; ny += rny; nz += rnz;
            hit = 1;
        }
    }

    /* 3. Oriented Boxes */
    for (int b = 0; b < col->n_box; ++b) {
        const double *bc = col->box_c + b * 3;
        const double *ax = col->box_axes + b * 9;
        const double *ex = col->box_ext + b * 3;
        double rel[3] = { p[0] - bc[0], p[1] - bc[1], p[2] - bc[2] };
        /* local = rel @ axes (columns are axes) -> local[j] = sum_i rel[i] * ax[i*3 + j] */
        double loc[3];
        mat3_T_vec(ax, rel, loc);
        double clamped[3] = {
            clamp_d(loc[0], -ex[0], ex[0]),
            clamp_d(loc[1], -ex[1], ex[1]),
            clamp_d(loc[2], -ex[2], ex[2]),
        };
        double dl[3] = { loc[0] - clamped[0], loc[1] - clamped[1], loc[2] - clamped[2] };
        double d2 = v3_norm2(dl);
        int inside = (d2 <= 1e-12);
        if (inside || d2 < eff_r * eff_r) {
            double n_loc[3] = {0.0, 0.0, 0.0};
            double pen_val = 0.0;
            if (inside) {
                double g0 = ex[0] - fabs(loc[0]);
                double g1 = ex[1] - fabs(loc[1]);
                double g2 = ex[2] - fabs(loc[2]);
                int axis_idx = 0;
                double gmin = g0;
                if (g1 < gmin) { gmin = g1; axis_idx = 1; }
                if (g2 < gmin) { gmin = g2; axis_idx = 2; }
                n_loc[axis_idx] = (loc[axis_idx] >= 0.0) ? 1.0 : -1.0;
                pen_val = gmin + eff_r;
            } else {
                double dv = sqrt(d2);
                double inv_d = 1.0 / (dv > 1e-12 ? dv : 1e-12);
                n_loc[0] = dl[0] * inv_d;
                n_loc[1] = dl[1] * inv_d;
                n_loc[2] = dl[2] * inv_d;
                pen_val = eff_r - dv;
            }
            double n_w[3];
            mat3_vec(ax, n_loc, n_w);
            px += n_w[0] * pen_val; py += n_w[1] * pen_val; pz += n_w[2] * pen_val;
            nx += n_w[0]; ny += n_w[1]; nz += n_w[2];
            hit = 1;
        }
    }

    /* 4. Planes */
    for (int k = 0; k < col->n_pln; ++k) {
        const double *pp = col->pln_p + k * 3;
        const double *pn = col->pln_n + k * 3;
        double sd = (p[0] - pp[0]) * pn[0] + (p[1] - pp[1]) * pn[1] + (p[2] - pp[2]) * pn[2];
        if (sd < eff_r) {
            double pen = eff_r - sd;
            px += pn[0] * pen; py += pn[1] * pen; pz += pn[2] * pen;
            nx += pn[0]; ny += pn[1]; nz += pn[2];
            hit = 1;
        }
    }

    push_out[0] = px; push_out[1] = py; push_out[2] = pz;
    if (hit) {
        double hl = sqrt(nx * nx + ny * ny + nz * nz);
        if (hl < 1e-8) hl = 1e-8;
        nrm_out[0] = nx / hl; nrm_out[1] = ny / hl; nrm_out[2] = nz / hl;
    } else {
        nrm_out[0] = 0.0; nrm_out[1] = 0.0; nrm_out[2] = 0.0;
    }
    return hit;
}

/* ---------- Top-Down Fast Position Projection ---------- */

static inline void project_positions_fast(
    int n,
    const int32_t *parent_idx,
    const uint8_t *pinned,
    double *pos,
    double *solved_heads,
    const double *base_heads,
    const double *child_head_gap,
    const double *base_dirs_world,
    const double *base_outward_w,
    const double *world_lengths,
    double stretch_stiff,
    const double *cos_lim,
    const double *sin_lim,
    int use_backstop,
    double bs_dist,
    double bs_rad
) {
    const double bs_offset = bs_dist + bs_rad;
    for (int i = 0; i < n; ++i) {
        int pi = parent_idx[i];
        double hx, hy, hz;
        if (pi >= 0) {
            hx = pos[pi * 3 + 0] + child_head_gap[i * 3 + 0];
            hy = pos[pi * 3 + 1] + child_head_gap[i * 3 + 1];
            hz = pos[pi * 3 + 2] + child_head_gap[i * 3 + 2];
        } else {
            hx = base_heads[i * 3 + 0];
            hy = base_heads[i * 3 + 1];
            hz = base_heads[i * 3 + 2];
        }
        solved_heads[i * 3 + 0] = hx;
        solved_heads[i * 3 + 1] = hy;
        solved_heads[i * 3 + 2] = hz;

        const double *rdir = base_dirs_world + i * 3;
        const double blen = world_lengths[i];
        if (pinned[i]) {
            pos[i * 3 + 0] = hx + rdir[0] * blen;
            pos[i * 3 + 1] = hy + rdir[1] * blen;
            pos[i * 3 + 2] = hz + rdir[2] * blen;
            continue;
        }

        double tx = pos[i * 3 + 0], ty = pos[i * 3 + 1], tz = pos[i * 3 + 2];
        if (use_backstop) {
            const double *outw = base_outward_w + i * 3;
            double bscx = (hx + rdir[0] * blen) - bs_offset * outw[0];
            double bscy = (hy + rdir[1] * blen) - bs_offset * outw[1];
            double bscz = (hz + rdir[2] * blen) - bs_offset * outw[2];
            double dx = tx - bscx, dy = ty - bscy, dz = tz - bscz;
            double d_bs = sqrt(dx * dx + dy * dy + dz * dz);
            if (d_bs < bs_rad) {
                double sc = bs_rad / (d_bs > 1e-8 ? d_bs : 1e-8);
                tx = bscx + dx * sc;
                ty = bscy + dy * sc;
                tz = bscz + dz * sc;
            }
        }

        double dvx = tx - hx, dvy = ty - hy, dvz = tz - hz;
        double d_len = sqrt(dvx * dvx + dvy * dvy + dvz * dvz);
        double ux, uy, uz;
        if (d_len > 1e-7) {
            double inv_l = 1.0 / d_len;
            ux = dvx * inv_l; uy = dvy * inv_l; uz = dvz * inv_l;
        } else {
            ux = rdir[0]; uy = rdir[1]; uz = rdir[2];
        }

        double dot = ux * rdir[0] + uy * rdir[1] + uz * rdir[2];
        double cl = cos_lim[i];
        if (dot < cl) {
            double sl = sin_lim[i];
            double ppx = ux - dot * rdir[0];
            double ppy = uy - dot * rdir[1];
            double ppz = uz - dot * rdir[2];
            double plen = sqrt(ppx * ppx + ppy * ppy + ppz * ppz);
            double inv_p = 1.0 / (plen > 1e-7 ? plen : 1e-7);
            ux = cl * rdir[0] + sl * (ppx * inv_p);
            uy = cl * rdir[1] + sl * (ppy * inv_p);
            uz = cl * rdir[2] + sl * (ppz * inv_p);
            double un = sqrt(ux * ux + uy * uy + uz * uz);
            if (un < 1e-8) un = 1e-8;
            ux /= un; uy /= un; uz /= un;
        }

        double proj_len = (stretch_stiff >= 0.9999) ? blen : (blen * stretch_stiff + d_len * (1.0 - stretch_stiff));
        pos[i * 3 + 0] = hx + ux * proj_len;
        pos[i * 3 + 1] = hy + uy * proj_len;
        pos[i * 3 + 2] = hz + uz * proj_len;
    }
}

/* ---------- Main Chain XPBD Step Entry Point ---------- */

typedef struct {
    int n_bones;
    int n_ext_anchors;      /* E + 1 (last slot is __RIG__) */
    int n_links;
    int n_self_pairs;
    int substeps;
    int use_backstop;
    int use_links;
    int use_col;
    int use_self_col;
    int initialized;

    double dt;
    double effective_mix;
    double world_inertia;
    double local_inertia;
    double world_damping_loc;
    double world_damping_rot;
    double max_world_speed;
    double gravity_falloff;
    double stretch_stiffness;
    double bs_dist;
    double bs_rad;
    double link_stiff;
    double link_max_stretch;
    double col_friction;
    double col_margin;
    double self_rad_scale;

    double gravity[3];
    double wind_dir[3];
    double wind_strength;
    double wind_turb;
    double wind_freq;
} BPChainConfig;

BP_API int bp_step_chain_group(
    const BPChainConfig *cfg,
    /* Topology arrays (immutable per compile) */
    const int32_t *parent_idx,       /* (N,) */
    const int32_t *ext_parent_idx,   /* (N,) index in 0..E */
    const int32_t *root_anchor_idx,  /* (N,) index in 0..E */
    const uint8_t *pinned,           /* (N,) */
    const double *rel_mats,          /* (N, 16) */
    const double *rest_lengths,      /* (N,) */
    const double *chain_t,           /* (N,) */
    const double *outward_local,     /* (N, 3) */
    /* Prebaked per-bone curve arrays */
    const double *stiff_arr,         /* (N,) */
    const double *angle_stiff_arr,   /* (N,) */
    const double *damp_arr,          /* (N,) */
    const double *grav_arr,          /* (N,) */
    const double *radii_arr,         /* (N,) */
    const double *cos_lim,           /* (N,) */
    const double *sin_lim,           /* (N,) */
    /* Lateral links & self-collision pairs */
    const int32_t *link_i,           /* (L,) */
    const int32_t *link_j,           /* (L,) */
    const double *link_rest,         /* (L,) */
    const int32_t *self_i,           /* (S,) */
    const int32_t *self_j,           /* (S,) */
    /* Per-frame external inputs */
    const double *ext_mats,          /* (E+1, 16) */
    const double *base_quats,        /* (N, 4) */
    const double *base_locs,         /* (N, 3) */
    const double *base_scales,       /* (N, 3) */
    const BPColliders *col,
    /* Mutable persistent solver state */
    double *pos,                     /* (N, 3) */
    double *vel,                     /* (N, 3) */
    double *prev_pos,                /* (N, 3) */
    double *heads,                   /* (N, 3) */
    double *prev_quats,              /* (N, 4) */
    double *prev_ext_pos,            /* (E+1, 3) */
    double *prev_ext_rot,            /* (E+1, 9) */
    double *link_stretch_ratios,     /* (L,) */
    double *sim_time_io,             /* (1,) */
    /* Output */
    double *out_quats                /* (N, 4) */
) {
    const int n = cfg->n_bones;
    const int n_anc = cfg->n_ext_anchors;
    if (n <= 0) return 0;

    /* Single contiguous scratch buffer (stack for typical rigs <= 256 bones, heap fallback if larger) */
    double stack_buf[256 * 56];
    uint8_t stack_flags[256];
    const size_t need_doubles = (size_t)n * 56 + (size_t)n_anc * 16;
    double *heap_buf = NULL;
    uint8_t *heap_flags = NULL;
    double *buf = stack_buf;
    uint8_t *hit_any = stack_flags;
    if (need_doubles > (sizeof(stack_buf) / sizeof(double))) {
        heap_buf = (double *)malloc(need_doubles * sizeof(double));
        if (!heap_buf) return -1;
        buf = heap_buf;
    }
    if (n > 256) {
        heap_flags = (uint8_t *)malloc((size_t)n);
        if (!heap_flags) { free(heap_buf); return -1; }
        hit_any = heap_flags;
    }

    double *base_world      = buf;                     /* 16*n */
    double *base_q_mats     = base_world + 16 * n;     /* 9*n */
    double *base_heads      = base_q_mats + 9 * n;     /* 3*n */
    double *base_tails      = base_heads + 3 * n;      /* 3*n */
    double *base_dirs_world = base_tails + 3 * n;      /* 3*n */
    double *base_outward_w  = base_dirs_world + 3 * n; /* 3*n */
    double *child_head_gap  = base_outward_w + 3 * n;  /* 3*n */
    double *pos_before      = child_head_gap + 3 * n;  /* 3*n */
    double *delta_accum     = pos_before + 3 * n;      /* 3*n */
    double *hit_nrm         = delta_accum + 3 * n;     /* 3*n */
    double *world_lengths   = hit_nrm + 3 * n;         /* 1*n */
    double *k_sp            = world_lengths + n;       /* 1*n */
    double *imp_denom       = k_sp + n;                /* 1*n */
    /* Reuse base_world for solved_world later (after substeps, base_world is no longer needed!) */
    double *anc_dp_eff      = imp_denom + n;           /* 3*n_anc */
    double *anc_p1          = anc_dp_eff + 3 * n_anc;  /* 3*n_anc */
    double *anc_drot        = anc_p1 + 3 * n_anc;      /* 9*n_anc */
    double *anc_do_dp       = anc_drot + 9 * n_anc;    /* 1*n_anc */

    /* 1. Compute Base Pose World FK */
    for (int i = 0; i < n; ++i) {
        const double *pm = (parent_idx[i] >= 0)
            ? (base_world + parent_idx[i] * 16)
            : (ext_mats + ext_parent_idx[i] * 16);
        double zm[16];
        mat4_mul(pm, rel_mats + i * 16, zm);
        const double *bl = base_locs + i * 3;
        if (bl[0] != 0.0 || bl[1] != 0.0 || bl[2] != 0.0) {
            zm[3]  += zm[0] * bl[0] + zm[1] * bl[1] + zm[2]  * bl[2];
            zm[7]  += zm[4] * bl[0] + zm[5] * bl[1] + zm[6]  * bl[2];
            zm[11] += zm[8] * bl[0] + zm[9] * bl[1] + zm[10] * bl[2];
        }
        double *qm = base_q_mats + i * 9;
        quat_to_rotmat(base_quats + i * 4, qm);

        double zrot[9], rot_m[9];
        mat4_rot3(zm, zrot);
        mat3_mul(zrot, qm, rot_m);

        const double *bs = base_scales + i * 3;
        double *wm = base_world + i * 16;
        wm[0] = rot_m[0] * bs[0]; wm[1] = rot_m[1] * bs[1]; wm[2]  = rot_m[2] * bs[2]; wm[3]  = zm[3];
        wm[4] = rot_m[3] * bs[0]; wm[5] = rot_m[4] * bs[1]; wm[6]  = rot_m[5] * bs[2]; wm[7]  = zm[7];
        wm[8] = rot_m[6] * bs[0]; wm[9] = rot_m[7] * bs[1]; wm[10] = rot_m[8] * bs[2]; wm[11] = zm[11];
        wm[12] = 0.0; wm[13] = 0.0; wm[14] = 0.0; wm[15] = 1.0;

        double hx = wm[3], hy = wm[7], hz = wm[11];
        double rl = rest_lengths[i];
        double tx = hx + wm[1] * rl;
        double ty = hy + wm[5] * rl;
        double tz = hz + wm[9] * rl;
        base_heads[i * 3 + 0] = hx; base_heads[i * 3 + 1] = hy; base_heads[i * 3 + 2] = hz;
        base_tails[i * 3 + 0] = tx; base_tails[i * 3 + 1] = ty; base_tails[i * 3 + 2] = tz;

        double dx = tx - hx, dy = ty - hy, dz = tz - hz;
        double wl = sqrt(dx * dx + dy * dy + dz * dz);
        if (wl < 1e-5) wl = 1e-5;
        world_lengths[i] = wl;
        base_dirs_world[i * 3 + 0] = dx / wl;
        base_dirs_world[i * 3 + 1] = dy / wl;
        base_dirs_world[i * 3 + 2] = dz / wl;

        double wrot[9], ow[3];
        mat4_rot3(wm, wrot);
        mat3_vec(wrot, outward_local + i * 3, ow);
        double ol = v3_norm(ow);
        if (ol < 1e-8) ol = 1e-8;
        base_outward_w[i * 3 + 0] = ow[0] / ol;
        base_outward_w[i * 3 + 1] = ow[1] / ol;
        base_outward_w[i * 3 + 2] = ow[2] / ol;
    }

    /* 2. Initialization frame */
    if (!cfg->initialized) {
        memcpy(pos, base_tails, (size_t)n * 3 * sizeof(double));
        memset(vel, 0, (size_t)n * 3 * sizeof(double));
        memcpy(prev_pos, base_tails, (size_t)n * 3 * sizeof(double));
        memcpy(heads, base_heads, (size_t)n * 3 * sizeof(double));
        memcpy(prev_quats, base_quats, (size_t)n * 4 * sizeof(double));
        memcpy(out_quats, base_quats, (size_t)n * 4 * sizeof(double));
        for (int a = 0; a < n_anc; ++a) {
            const double *em = ext_mats + a * 16;
            prev_ext_pos[a * 3 + 0] = em[3];
            prev_ext_pos[a * 3 + 1] = em[7];
            prev_ext_pos[a * 3 + 2] = em[11];
            orthonormal_rot3_from_mat4(em, prev_ext_rot + a * 9);
        }
        if (link_stretch_ratios) {
            for (int k = 0; k < cfg->n_links; ++k) link_stretch_ratios[k] = 1.0;
        }
        free(heap_buf);
        free(heap_flags);
        return 1;
    }

    const double dt = clamp_d(cfg->dt, 1e-4, 0.1);
    const int substeps = cfg->substeps < 1 ? 1 : (cfg->substeps > 8 ? 8 : cfg->substeps);
    const double sub_dt = dt / (double)substeps;
    const double max_speed = cfg->max_world_speed;

    /* 3. Per-External-Anchor Rigid Carry-Over */
    const double carry_loc = 1.0 - cfg->world_inertia * (1.0 - cfg->world_damping_loc);
    const double carry_rot = 1.0 - cfg->local_inertia * (1.0 - cfg->world_damping_rot);
    for (int a = 0; a < n_anc; ++a) {
        const double *em = ext_mats + a * 16;
        double p1[3] = { em[3], em[7], em[11] };
        double r1[9];
        orthonormal_rot3_from_mat4(em, r1);
        const double *p0 = prev_ext_pos + a * 3;
        const double *r0 = prev_ext_rot + a * 9;

        double dp[3] = { p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2] };
        double dp_norm = v3_norm(dp);
        double eff_carry = carry_loc;
        if (dp_norm > max_speed * dt && dp_norm > 1e-6) {
            double c2 = 1.0 - (max_speed * dt) / dp_norm;
            if (c2 > eff_carry) eff_carry = c2;
        }
        anc_dp_eff[a * 3 + 0] = dp[0] * eff_carry;
        anc_dp_eff[a * 3 + 1] = dp[1] * eff_carry;
        anc_dp_eff[a * 3 + 2] = dp[2] * eff_carry;
        anc_do_dp[a] = (eff_carry > 1e-5) ? 1.0 : 0.0;
        anc_p1[a * 3 + 0] = p1[0]; anc_p1[a * 3 + 1] = p1[1]; anc_p1[a * 3 + 2] = p1[2];
        mat3_mul_T(r1, r0, anc_drot + a * 9);

        prev_ext_pos[a * 3 + 0] = p1[0]; prev_ext_pos[a * 3 + 1] = p1[1]; prev_ext_pos[a * 3 + 2] = p1[2];
        memcpy(prev_ext_rot + a * 9, r1, 9 * sizeof(double));
    }

    const int do_rot = (carry_rot > 1e-5);
    const double one_m_rot = 1.0 - carry_rot;
    for (int i = 0; i < n; ++i) {
        int a = root_anchor_idx[i];
        if (anc_do_dp[a] > 0.5) {
            pos[i * 3 + 0] += anc_dp_eff[a * 3 + 0];
            pos[i * 3 + 1] += anc_dp_eff[a * 3 + 1];
            pos[i * 3 + 2] += anc_dp_eff[a * 3 + 2];
        }
        if (do_rot) {
            const double *p1 = anc_p1 + a * 3;
            const double *dr = anc_drot + a * 9;
            double rp[3] = { pos[i * 3 + 0] - p1[0], pos[i * 3 + 1] - p1[1], pos[i * 3 + 2] - p1[2] };
            double rot_p[3], rot_v[3];
            mat3_vec(dr, rp, rot_p);
            mat3_vec(dr, vel + i * 3, rot_v);
            pos[i * 3 + 0] = pos[i * 3 + 0] * one_m_rot + (rot_p[0] + p1[0]) * carry_rot;
            pos[i * 3 + 1] = pos[i * 3 + 1] * one_m_rot + (rot_p[1] + p1[1]) * carry_rot;
            pos[i * 3 + 2] = pos[i * 3 + 2] * one_m_rot + (rot_p[2] + p1[2]) * carry_rot;
            vel[i * 3 + 0] = vel[i * 3 + 0] * one_m_rot + rot_v[0] * carry_rot;
            vel[i * 3 + 1] = vel[i * 3 + 1] * one_m_rot + rot_v[1] * carry_rot;
            vel[i * 3 + 2] = vel[i * 3 + 2] * one_m_rot + rot_v[2] * carry_rot;
        }
    }

    /* 4. Pre-substep parameters */
    double g_norm = v3_norm(cfg->gravity);
    double g_dir[3] = { 0.0, 0.0, -1.0 };
    if (g_norm > 1e-6) {
        g_dir[0] = cfg->gravity[0] / g_norm;
        g_dir[1] = cfg->gravity[1] / g_norm;
        g_dir[2] = cfg->gravity[2] / g_norm;
    }
    double wd[3] = { cfg->wind_dir[0], cfg->wind_dir[1], cfg->wind_dir[2] };
    double wdl = v3_norm(wd);
    if (wdl > 1e-6) { wd[0] /= wdl; wd[1] /= wdl; wd[2] /= wdl; }
    else { wd[0] = 1.0; wd[1] = 0.0; wd[2] = 0.0; }
    double z_up[3] = { 0.0, 0.0, 1.0 };
    double wind_ortho[3];
    v3_cross(wd, z_up, wind_ortho);
    if (v3_norm(wind_ortho) < 1e-5) { wind_ortho[0] = 0.0; wind_ortho[1] = 1.0; wind_ortho[2] = 0.0; }

    int has_free = 0;
    for (int i = 0; i < n; ++i) {
        if (!pinned[i]) has_free = 1;
        int pi = parent_idx[i];
        if (pi >= 0) {
            child_head_gap[i * 3 + 0] = base_heads[i * 3 + 0] - base_tails[pi * 3 + 0];
            child_head_gap[i * 3 + 1] = base_heads[i * 3 + 1] - base_tails[pi * 3 + 1];
            child_head_gap[i * 3 + 2] = base_heads[i * 3 + 2] - base_tails[pi * 3 + 2];
            heads[i * 3 + 0] = pos[pi * 3 + 0] + child_head_gap[i * 3 + 0];
            heads[i * 3 + 1] = pos[pi * 3 + 1] + child_head_gap[i * 3 + 1];
            heads[i * 3 + 2] = pos[pi * 3 + 2] + child_head_gap[i * 3 + 2];
        } else {
            child_head_gap[i * 3 + 0] = 0.0;
            child_head_gap[i * 3 + 1] = 0.0;
            child_head_gap[i * 3 + 2] = 0.0;
            heads[i * 3 + 0] = base_heads[i * 3 + 0];
            heads[i * 3 + 1] = base_heads[i * 3 + 1];
            heads[i * 3 + 2] = base_heads[i * 3 + 2];
        }
        double align_g = v3_dot(base_dirs_world + i * 3, g_dir);
        double falloff = 1.0 - cfg->gravity_falloff * clamp_d(0.5 * (1.0 - align_g), 0.0, 1.0);
        double eff_s = clamp_d((0.55 * stiff_arr[i] + 0.45 * angle_stiff_arr[i]) * falloff, 0.0, 1.0);
        double omega = 2.0 * M_PI * (0.60 + 4.80 * eff_s);
        double zeta = 0.16 + 1.35 * damp_arr[i];
        double ks = omega * omega;
        double cs = 2.0 * zeta * omega;
        k_sp[i] = ks;
        imp_denom[i] = 1.0 + sub_dt * cs + (sub_dt * sub_dt) * ks;
    }

    const int use_links = cfg->use_links && (cfg->n_links > 0);
    const double link_k_base = use_links
        ? (1.0 - pow((1.0 - cfg->link_stiff * 0.85) > 1e-4 ? (1.0 - cfg->link_stiff * 0.85) : 1e-4, 1.0 / (double)substeps))
        : 0.0;
    const double link_k_over = link_k_base > 0.75 ? link_k_base : 0.75;
    const int use_col = cfg->use_col && has_free && (col != NULL) && (col->n_sph + col->n_cap + col->n_box + col->n_pln > 0);
    const int use_self = cfg->use_self_col && (cfg->n_self_pairs > 0);
    const double fric_keep = (cfg->col_friction > 1e-4)
        ? pow((1.0 - cfg->col_friction) > 0.05 ? (1.0 - cfg->col_friction) : 0.05, 1.0 / (double)substeps)
        : 1.0;

    /* 5. Substep Integration Loop */
    double sim_t = *sim_time_io;
    for (int s_idx = 0; s_idx < substeps; ++s_idx) {
        sim_t += sub_dt;
        memcpy(pos_before, pos, (size_t)n * 3 * sizeof(double));

        const int has_wind = (cfg->wind_strength > 1e-5);
        const double phase = has_wind ? (sim_t * cfg->wind_freq * 2.0 * M_PI) : 0.0;

        /* 5.1 Implicit Spring-Damper Prediction */
        for (int i = 0; i < n; ++i) {
            double gs = grav_arr[i];
            double ax = cfg->gravity[0] * gs;
            double ay = cfg->gravity[1] * gs;
            double az = cfg->gravity[2] * gs;
            if (has_wind) {
                double sp = pos[i * 3 + 0] * 3.7 + pos[i * 3 + 1] * 2.9 + pos[i * 3 + 2] * 4.3 + chain_t[i] * 2.4;
                double gust = 1.0 + cfg->wind_turb * (0.65 * sin(phase + sp) + 0.35 * cos(phase * 1.73 - sp * 0.7));
                double fl = 0.28 * cfg->wind_turb * sin(phase * 1.37 + sp * 1.3);
                double ws = cfg->wind_strength;
                ax += (ws * gust) * wd[0] + (ws * fl) * wind_ortho[0];
                ay += (ws * gust) * wd[1] + (ws * fl) * wind_ortho[1];
                az += (ws * gust) * wd[2] + (ws * fl) * wind_ortho[2];
            }
            double bl = world_lengths[i];
            double tx = heads[i * 3 + 0] + base_dirs_world[i * 3 + 0] * bl;
            double ty = heads[i * 3 + 1] + base_dirs_world[i * 3 + 1] * bl;
            double tz = heads[i * 3 + 2] + base_dirs_world[i * 3 + 2] * bl;
            double ks = k_sp[i];
            double inv_den = 1.0 / imp_denom[i];
            double vx = (vel[i * 3 + 0] + sub_dt * (ax + ks * (tx - pos[i * 3 + 0]))) * inv_den;
            double vy = (vel[i * 3 + 1] + sub_dt * (ay + ks * (ty - pos[i * 3 + 1]))) * inv_den;
            double vz = (vel[i * 3 + 2] + sub_dt * (az + ks * (tz - pos[i * 3 + 2]))) * inv_den;
            double vn = sqrt(vx * vx + vy * vy + vz * vz);
            if (vn > max_speed) {
                double sc = max_speed / vn;
                vx *= sc; vy *= sc; vz *= sc;
            }
            vel[i * 3 + 0] = vx; vel[i * 3 + 1] = vy; vel[i * 3 + 2] = vz;
            pos[i * 3 + 0] += sub_dt * vx;
            pos[i * 3 + 1] += sub_dt * vy;
            pos[i * 3 + 2] += sub_dt * vz;
        }

        /* 5.2 Pre-Collision Top-Down Projection */
        project_positions_fast(
            n, parent_idx, pinned, pos, heads, base_heads, child_head_gap,
            base_dirs_world, base_outward_w, world_lengths,
            cfg->stretch_stiffness, cos_lim, sin_lim,
            cfg->use_backstop, cfg->bs_dist, cfg->bs_rad
        );

        /* 5.3 Horizontal Lateral Links (exact simultaneous accumulation parity with np.add.at) */
        if (use_links) {
            memset(delta_accum, 0, (size_t)n * 3 * sizeof(double));
            for (int k = 0; k < cfg->n_links; ++k) {
                int ia = link_i[k], ib = link_j[k];
                double wi = pinned[ia] ? 0.0 : 1.0;
                double wj = pinned[ib] ? 0.0 : 1.0;
                double wsum = wi + wj;
                if (wsum <= 1e-6) continue;
                double dx = pos[ib * 3 + 0] - pos[ia * 3 + 0];
                double dy = pos[ib * 3 + 1] - pos[ia * 3 + 1];
                double dz = pos[ib * 3 + 2] - pos[ia * 3 + 2];
                double dlen = sqrt(dx * dx + dy * dy + dz * dz);
                double inv_d = 1.0 / (dlen > 1e-8 ? dlen : 1e-8);
                double lrest = link_rest[k];
                double err = dlen - lrest;
                double ke = (dlen > lrest * cfg->link_max_stretch) ? link_k_over : link_k_base;
                double cx = (err * ke) * (dx * inv_d);
                double cy = (err * ke) * (dy * inv_d);
                double cz = (err * ke) * (dz * inv_d);
                double wia = wi / wsum, wjb = wj / wsum;
                delta_accum[ia * 3 + 0] += cx * wia;
                delta_accum[ia * 3 + 1] += cy * wia;
                delta_accum[ia * 3 + 2] += cz * wia;
                delta_accum[ib * 3 + 0] -= cx * wjb;
                delta_accum[ib * 3 + 1] -= cy * wjb;
                delta_accum[ib * 3 + 2] -= cz * wjb;
            }
            for (int i = 0; i < n * 3; ++i) pos[i] += delta_accum[i];
        }

        /* 5.4 Full-Segment Midpoint + Tip Collision */
        int any_col_hit = 0;
        if (use_col) {
            for (int i = 0; i < n; ++i) {
                if (pinned[i]) {
                    hit_any[i] = 0;
                    continue;
                }
                double mid[3] = {
                    0.5 * (heads[i * 3 + 0] + pos[i * 3 + 0]),
                    0.5 * (heads[i * 3 + 1] + pos[i * 3 + 1]),
                    0.5 * (heads[i * 3 + 2] + pos[i * 3 + 2]),
                };
                double p_mid[3], n_mid[3];
                int h_mid = resolve_point_colliders(mid, radii_arr[i] * 0.90 + cfg->col_margin, col, p_mid, n_mid);
                if (h_mid) {
                    pos[i * 3 + 0] += p_mid[0] * 0.85;
                    pos[i * 3 + 1] += p_mid[1] * 0.85;
                    pos[i * 3 + 2] += p_mid[2] * 0.85;
                }
                double p_tip[3], n_tip[3];
                int h_tip = resolve_point_colliders(pos + i * 3, radii_arr[i] + cfg->col_margin, col, p_tip, n_tip);
                if (h_tip) {
                    pos[i * 3 + 0] += p_tip[0];
                    pos[i * 3 + 1] += p_tip[1];
                    pos[i * 3 + 2] += p_tip[2];
                }
                if (h_mid || h_tip) {
                    hit_any[i] = 1;
                    any_col_hit = 1;
                    const double *hn = h_tip ? n_tip : n_mid;
                    hit_nrm[i * 3 + 0] = hn[0];
                    hit_nrm[i * 3 + 1] = hn[1];
                    hit_nrm[i * 3 + 2] = hn[2];
                } else {
                    hit_any[i] = 0;
                }
            }
        }

        /* 5.5 Optional Inter-Chain Self-Collision */
        if (use_self) {
            memset(delta_accum, 0, (size_t)n * 3 * sizeof(double));
            const double rsc = cfg->self_rad_scale;
            int any_sc = 0;
            for (int k = 0; k < cfg->n_self_pairs; ++k) {
                int ia = self_i[k], ib = self_j[k];
                double min_d = (radii_arr[ia] + radii_arr[ib]) * rsc;
                double dx = pos[ib * 3 + 0] - pos[ia * 3 + 0];
                if (fabs(dx) >= min_d) continue;
                double dy = pos[ib * 3 + 1] - pos[ia * 3 + 1];
                if (fabs(dy) >= min_d) continue;
                double dz = pos[ib * 3 + 2] - pos[ia * 3 + 2];
                if (fabs(dz) >= min_d) continue;
                double d2 = dx * dx + dy * dy + dz * dz;
                if (d2 < min_d * min_d) {
                    double dist = sqrt(d2 > 1e-12 ? d2 : 1e-12);
                    double pen = (min_d - dist) * 0.5 * 0.45;
                    double inv_d = 1.0 / dist;
                    double cx = dx * inv_d * pen, cy = dy * inv_d * pen, cz = dz * inv_d * pen;
                    delta_accum[ia * 3 + 0] -= cx; delta_accum[ia * 3 + 1] -= cy; delta_accum[ia * 3 + 2] -= cz;
                    delta_accum[ib * 3 + 0] += cx; delta_accum[ib * 3 + 1] += cy; delta_accum[ib * 3 + 2] += cz;
                    any_sc = 1;
                }
            }
            if (any_sc) {
                for (int i = 0; i < n * 3; ++i) pos[i] += delta_accum[i];
            }
        }

        /* 5.6 Post-Collision Strict Length Projection */
        if (use_links || use_col || use_self) {
            project_positions_fast(
                n, parent_idx, pinned, pos, heads, base_heads, child_head_gap,
                base_dirs_world, base_outward_w, world_lengths,
                1.0, cos_lim, sin_lim,
                cfg->use_backstop, cfg->bs_dist, cfg->bs_rad
            );
        }

        /* 5.7 Macklin XPBD Velocity Derivation + Tangential Collision Friction */
        const double inv_sub_dt = 1.0 / sub_dt;
        for (int i = 0; i < n; ++i) {
            double vx = (pos[i * 3 + 0] - pos_before[i * 3 + 0]) * inv_sub_dt;
            double vy = (pos[i * 3 + 1] - pos_before[i * 3 + 1]) * inv_sub_dt;
            double vz = (pos[i * 3 + 2] - pos_before[i * 3 + 2]) * inv_sub_dt;
            if (any_col_hit && cfg->col_friction > 1e-4 && hit_any[i]) {
                const double *hn = hit_nrm + i * 3;
                double vn = vx * hn[0] + vy * hn[1] + vz * hn[2];
                double vnx = vn * hn[0], vny = vn * hn[1], vnz = vn * hn[2];
                vx = vnx + (vx - vnx) * fric_keep;
                vy = vny + (vy - vny) * fric_keep;
                vz = vnz + (vz - vnz) * fric_keep;
            }
            vel[i * 3 + 0] = vx; vel[i * 3 + 1] = vy; vel[i * 3 + 2] = vz;
        }
    }
    *sim_time_io = sim_t;

    /* 6. Extract Exact Hierarchical PoseBone Local Quaternions ONCE (reuse base_world buffer as solved_world) */
    double *solved_world = base_world;
    const double eff_mix = cfg->effective_mix;
    for (int i = 0; i < n; ++i) {
        const double *pm = (parent_idx[i] >= 0)
            ? (solved_world + parent_idx[i] * 16)
            : (ext_mats + ext_parent_idx[i] * 16);
        double zm[16];
        mat4_mul(pm, rel_mats + i * 16, zm);
        const double *bl = base_locs + i * 3;
        if (bl[0] != 0.0 || bl[1] != 0.0 || bl[2] != 0.0) {
            zm[3]  += zm[0] * bl[0] + zm[1] * bl[1] + zm[2]  * bl[2];
            zm[7]  += zm[4] * bl[0] + zm[5] * bl[1] + zm[6]  * bl[2];
            zm[11] += zm[8] * bl[0] + zm[9] * bl[1] + zm[10] * bl[2];
        }
        double hx = zm[3], hy = zm[7], hz = zm[11];
        heads[i * 3 + 0] = hx; heads[i * 3 + 1] = hy; heads[i * 3 + 2] = hz;

        double zrot[9], base_rot_w[9];
        mat4_rot3(zm, zrot);
        const double *bqm = base_q_mats + i * 9;
        mat3_mul(zrot, bqm, base_rot_w);

        double rdir_loc[3] = { base_rot_w[1], base_rot_w[4], base_rot_w[7] };
        double rl_n = v3_norm(rdir_loc);
        if (rl_n < 1e-8) rl_n = 1e-8;
        rdir_loc[0] /= rl_n; rdir_loc[1] /= rl_n; rdir_loc[2] /= rl_n;

        double dv[3] = { pos[i * 3 + 0] - hx, pos[i * 3 + 1] - hy, pos[i * 3 + 2] - hz };
        double d_len = v3_norm(dv);
        double d_unit[3];
        if (d_len > 1e-7) {
            d_unit[0] = dv[0] / d_len; d_unit[1] = dv[1] / d_len; d_unit[2] = dv[2] / d_len;
        } else {
            d_unit[0] = rdir_loc[0]; d_unit[1] = rdir_loc[1]; d_unit[2] = rdir_loc[2];
        }

        const double wl = world_lengths[i];
        if (pinned[i]) {
            pos[i * 3 + 0] = hx + rdir_loc[0] * wl;
            pos[i * 3 + 1] = hy + rdir_loc[1] * wl;
            pos[i * 3 + 2] = hz + rdir_loc[2] * wl;
        } else {
            pos[i * 3 + 0] = hx + d_unit[0] * wl;
            pos[i * 3 + 1] = hy + d_unit[1] * wl;
            pos[i * 3 + 2] = hz + d_unit[2] * wl;
        }

        double q_sim[4];
        if (pinned[i]) {
            memcpy(q_sim, base_quats + i * 4, 4 * sizeof(double));
        } else {
            double inv_zrot[9];
            mat3_inv(zrot, inv_zrot);
            double sim_dir_loc[3];
            mat3_vec(inv_zrot, d_unit, sim_dir_loc);
            double sl = v3_norm(sim_dir_loc);
            if (sl < 1e-8) sl = 1e-8;
            sim_dir_loc[0] /= sl; sim_dir_loc[1] /= sl; sim_dir_loc[2] /= sl;

            double base_dir_loc[3] = { bqm[1], bqm[4], bqm[7] };
            double bdl = v3_norm(base_dir_loc);
            if (bdl < 1e-8) bdl = 1e-8;
            base_dir_loc[0] /= bdl; base_dir_loc[1] /= bdl; base_dir_loc[2] /= bdl;

            double dq[4];
            quat_from_two_unit_vecs(base_dir_loc, sim_dir_loc, dq);
            quat_mul(dq, base_quats + i * 4, q_sim);
            double ql = sqrt(q_sim[0] * q_sim[0] + q_sim[1] * q_sim[1] + q_sim[2] * q_sim[2] + q_sim[3] * q_sim[3]);
            if (ql < 1e-12) ql = 1e-12;
            q_sim[0] /= ql; q_sim[1] /= ql; q_sim[2] /= ql; q_sim[3] /= ql;
        }

        double q_sim_m[9], w_rot[9];
        quat_to_rotmat(q_sim, q_sim_m);
        mat3_mul(zrot, q_sim_m, w_rot);
        const double *bs = base_scales + i * 3;
        double *swm = solved_world + i * 16;
        swm[0] = w_rot[0] * bs[0]; swm[1] = w_rot[1] * bs[1]; swm[2]  = w_rot[2] * bs[2]; swm[3]  = hx;
        swm[4] = w_rot[3] * bs[0]; swm[5] = w_rot[4] * bs[1]; swm[6]  = w_rot[5] * bs[2]; swm[7]  = hy;
        swm[8] = w_rot[6] * bs[0]; swm[9] = w_rot[7] * bs[1]; swm[10] = w_rot[8] * bs[2]; swm[11] = hz;
        swm[12] = 0.0; swm[13] = 0.0; swm[14] = 0.0; swm[15] = 1.0;

        /* Blend with base_quats via effective_mix & maintain hemisphere continuity */
        double *oq = out_quats + i * 4;
        quat_slerp(base_quats + i * 4, q_sim, eff_mix, oq);
        const double *pq = prev_quats + i * 4;
        if (oq[0] * pq[0] + oq[1] * pq[1] + oq[2] * pq[2] + oq[3] * pq[3] < 0.0) {
            oq[0] = -oq[0]; oq[1] = -oq[1]; oq[2] = -oq[2]; oq[3] = -oq[3];
        }
        memcpy(prev_quats + i * 4, oq, 4 * sizeof(double));
    }

    /* Update link stretch ratios & prev_pos */
    if (link_stretch_ratios && link_i && link_j && link_rest) {
        for (int k = 0; k < cfg->n_links; ++k) {
            int ia = link_i[k], ib = link_j[k];
            double dx = pos[ib * 3 + 0] - pos[ia * 3 + 0];
            double dy = pos[ib * 3 + 1] - pos[ia * 3 + 1];
            double dz = pos[ib * 3 + 2] - pos[ia * 3 + 2];
            double lr = link_rest[k] > 1e-6 ? link_rest[k] : 1e-6;
            link_stretch_ratios[k] = sqrt(dx * dx + dy * dy + dz * dz) / lr;
        }
    }
    memcpy(prev_pos, pos, (size_t)n * 3 * sizeof(double));

    free(heap_buf);
    free(heap_flags);
    return 0;
}

/* ---------- 6-DoF Volume-Preserving Soft-Tissue Unit Solver ---------- */

static inline double smooth_soft_clamp_ratio(double r, double knee) {
    if (r <= knee) return r;
    double rem = (1.0 - knee) > 1e-4 ? (1.0 - knee) : 1e-4;
    return knee + rem * tanh((r - knee) / rem);
}

static inline void soft_clamp_vec3(double u[3], const double limits[3]) {
    double l0 = limits[0] > 1e-5 ? limits[0] : 1e-5;
    double l1 = limits[1] > 1e-5 ? limits[1] : 1e-5;
    double l2 = limits[2] > 1e-5 ? limits[2] : 1e-5;
    double n0 = u[0] / l0, n1 = u[1] / l1, n2 = u[2] / l2;
    double r = sqrt(n0 * n0 + n1 * n1 + n2 * n2);
    if (r <= 1e-8) return;
    double rc = smooth_soft_clamp_ratio(r, 0.65);
    double sc = rc / r;
    u[0] = (n0 * sc) * l0;
    u[1] = (n1 * sc) * l1;
    u[2] = (n2 * sc) * l2;
}

typedef struct {
    int substeps;
    int swap_xz;
    int vol_preserve;
    int use_col;
    double dt;
    double effective_mix;
    double omega_lat;
    double omega_out;
    double omega_vert;
    double zeta;
    double g_unit_w[3];
    double grav_sag;
    double rot_inertia;
    double lim_lat;
    double lim_out;
    double lim_vert;
    double max_ang_vert_rad;
    double max_ang_lat_rad;
    double squash_strength;
    double max_stretch;
    double max_squish;
    double immobile;
    double max_accel;
    double radius;
    double col_push;
    double bone_length;
} BPSoftUnitConfig;

BP_API void bp_step_soft_tissue_unit(
    const BPSoftUnitConfig *cfg,
    const double deform_mat[16],
    const BPColliders *eff_col,
    /* Persistent unit state */
    double prev_anchor_pos[3],
    double prev_anchor_vel[3],
    double prev_anchor_rot[9],
    double disp[3],
    double vel[3],
    double ang[2],
    double ang_vel[2],
    double prev_quat[4],
    double world_center[3],
    /* Outputs */
    double out_loc[3],
    double out_quat[4],
    double out_scale[3]
) {
    double c0 = sqrt(deform_mat[0] * deform_mat[0] + deform_mat[4] * deform_mat[4] + deform_mat[8] * deform_mat[8]);
    double c1 = sqrt(deform_mat[1] * deform_mat[1] + deform_mat[5] * deform_mat[5] + deform_mat[9] * deform_mat[9]);
    double c2 = sqrt(deform_mat[2] * deform_mat[2] + deform_mat[6] * deform_mat[6] + deform_mat[10] * deform_mat[10]);
    if (c0 < 1e-8) c0 = 1e-8;
    if (c1 < 1e-8) c1 = 1e-8;
    if (c2 < 1e-8) c2 = 1e-8;
    double rot_ortho[9] = {
        deform_mat[0] / c0, deform_mat[1] / c1, deform_mat[2] / c2,
        deform_mat[4] / c0, deform_mat[5] / c1, deform_mat[6] / c2,
        deform_mat[8] / c0, deform_mat[9] / c1, deform_mat[10] / c2,
    };
    double blen = cfg->bone_length > 0.02 ? cfg->bone_length : 0.02;
    double anchor_pos[3] = {
        deform_mat[3]  + rot_ortho[1] * (0.60 * blen * c1),
        deform_mat[7]  + rot_ortho[4] * (0.60 * blen * c1),
        deform_mat[11] + rot_ortho[7] * (0.60 * blen * c1),
    };

    double omega[3], limits[3], omega_ang[2], ang_limits[2];
    int vert_axis;
    if (cfg->swap_xz) {
        omega[0] = cfg->omega_vert; omega[1] = cfg->omega_out; omega[2] = cfg->omega_lat;
        limits[0] = cfg->lim_vert;  limits[1] = cfg->lim_out;  limits[2] = cfg->lim_lat;
        omega_ang[0] = 0.82 * cfg->omega_lat;  omega_ang[1] = 0.78 * cfg->omega_vert;
        ang_limits[0] = cfg->max_ang_lat_rad;  ang_limits[1] = cfg->max_ang_vert_rad;
        vert_axis = 0;
    } else {
        omega[0] = cfg->omega_lat;  omega[1] = cfg->omega_out; omega[2] = cfg->omega_vert;
        limits[0] = cfg->lim_lat;   limits[1] = cfg->lim_out;  limits[2] = cfg->lim_vert;
        omega_ang[0] = 0.78 * cfg->omega_vert; omega_ang[1] = 0.82 * cfg->omega_lat;
        ang_limits[0] = cfg->max_ang_vert_rad; ang_limits[1] = cfg->max_ang_lat_rad;
        vert_axis = 2;
    }

    const double dt = clamp_d(cfg->dt, 1e-4, 0.1);
    const int substeps = cfg->substeps < 1 ? 1 : (cfg->substeps > 8 ? 8 : cfg->substeps);
    const double sub_dt = dt / (double)substeps;

    double cur_vel[3] = {
        (anchor_pos[0] - prev_anchor_pos[0]) / dt,
        (anchor_pos[1] - prev_anchor_pos[1]) / dt,
        (anchor_pos[2] - prev_anchor_pos[2]) / dt,
    };
    double raw_accel[3] = {
        (cur_vel[0] - prev_anchor_vel[0]) / dt,
        (cur_vel[1] - prev_anchor_vel[1]) / dt,
        (cur_vel[2] - prev_anchor_vel[2]) / dt,
    };
    double drot[9];
    mat3_mul_T(rot_ortho, prev_anchor_rot, drot);
    double ang_kick[3] = {
        (drot[7] - drot[5]) * (0.5 / dt),
        (drot[2] - drot[6]) * (0.5 / dt),
        (drot[3] - drot[1]) * (0.5 / dt),
    };
    double lever_vec[3] = {
        rot_ortho[1] * (0.65 * blen),
        rot_ortho[4] * (0.65 * blen),
        rot_ortho[7] * (0.65 * blen),
    };
    double tang[3];
    v3_cross(ang_kick, lever_vec, tang);
    double k_lin_a = 1.0 - cfg->immobile;
    double k_tan_a = 0.65 * (1.0 - cfg->immobile * 0.5) / dt;
    double tot_acc[3] = {
        raw_accel[0] * k_lin_a + tang[0] * k_tan_a,
        raw_accel[1] * k_lin_a + tang[1] * k_tan_a,
        raw_accel[2] * k_lin_a + tang[2] * k_tan_a,
    };
    double amag = v3_norm(tot_acc);
    if (amag > cfg->max_accel && amag > 1e-6) {
        double s = cfg->max_accel / amag;
        tot_acc[0] *= s; tot_acc[1] *= s; tot_acc[2] *= s;
    }

    memcpy(prev_anchor_pos, anchor_pos, 3 * sizeof(double));
    memcpy(prev_anchor_vel, cur_vel, 3 * sizeof(double));
    memcpy(prev_anchor_rot, rot_ortho, 9 * sizeof(double));

    double drive_acc_l[3], g_local[3];
    mat3_T_vec(rot_ortho, tot_acc, drive_acc_l);
    drive_acc_l[0] = -drive_acc_l[0]; drive_acc_l[1] = -drive_acc_l[1]; drive_acc_l[2] = -drive_acc_l[2];
    mat3_T_vec(rot_ortho, cfg->g_unit_w, g_local);

    double eq_disp[3] = { g_local[0] * cfg->grav_sag, g_local[1] * cfg->grav_sag, g_local[2] * cfg->grav_sag };
    double eff_lever = (blen * 0.88) > 0.04 ? (blen * 0.88) : 0.04;
    double drive_torque[2] = {
        (drive_acc_l[2] / eff_lever) * cfg->rot_inertia,
        (-drive_acc_l[0] / eff_lever) * cfg->rot_inertia,
    };
    double eq_ang[2] = {
        g_local[2] * (cfg->grav_sag / eff_lever) * 1.15,
        -g_local[0] * (cfg->grav_sag / eff_lever) * 1.15,
    };

    double k_lin[3], denom_lin[3], k_ang[2], denom_ang[2];
    for (int j = 0; j < 3; ++j) {
        k_lin[j] = omega[j] * omega[j];
        denom_lin[j] = 1.0 + sub_dt * (2.0 * cfg->zeta * omega[j]) + (sub_dt * sub_dt) * k_lin[j];
    }
    for (int j = 0; j < 2; ++j) {
        k_ang[j] = omega_ang[j] * omega_ang[j];
        denom_ang[j] = 1.0 + sub_dt * (2.0 * cfg->zeta * omega_ang[j]) + (sub_dt * sub_dt) * k_ang[j];
    }
    const double min_inward_y = -0.50 * cfg->lim_out;

    for (int s = 0; s < substeps; ++s) {
        for (int j = 0; j < 3; ++j) {
            vel[j] = (vel[j] + sub_dt * (drive_acc_l[j] - k_lin[j] * (disp[j] - eq_disp[j]))) / denom_lin[j];
            disp[j] += sub_dt * vel[j];
        }
        for (int j = 0; j < 2; ++j) {
            ang_vel[j] = (ang_vel[j] + sub_dt * (drive_torque[j] - k_ang[j] * (ang[j] - eq_ang[j]))) / denom_ang[j];
            ang[j] += sub_dt * ang_vel[j];
        }
        if (disp[1] < min_inward_y) {
            disp[1] = min_inward_y;
            if (vel[1] < 0.0) vel[1] *= -0.15;
        }
        soft_clamp_vec3(disp, limits);
        double al0 = ang_limits[0] > 1e-5 ? ang_limits[0] : 1e-5;
        double al1 = ang_limits[1] > 1e-5 ? ang_limits[1] : 1e-5;
        double na0 = ang[0] / al0, na1 = ang[1] / al1;
        double r_ang = sqrt(na0 * na0 + na1 * na1);
        if (r_ang > 1e-8) {
            double rc = smooth_soft_clamp_ratio(r_ang, 0.65);
            double sc = rc / r_ang;
            ang[0] = (na0 * sc) * al0;
            ang[1] = (na1 * sc) * al1;
        }
    }

    double rot_disp[3];
    mat3_vec(rot_ortho, disp, rot_disp);
    double cw[3] = { anchor_pos[0] + rot_disp[0], anchor_pos[1] + rot_disp[1], anchor_pos[2] + rot_disp[2] };
    if (cfg->use_col && cfg->col_push > 1e-4 && eff_col != NULL &&
        (eff_col->n_sph + eff_col->n_cap + eff_col->n_box + eff_col->n_pln > 0)) {
        double push_w[3], nrm_w[3];
        if (resolve_point_colliders(cw, cfg->radius + 0.002, eff_col, push_w, nrm_w)) {
            double push_l[3];
            mat3_T_vec(rot_ortho, push_w, push_l);
            push_l[0] *= cfg->col_push; push_l[1] *= cfg->col_push; push_l[2] *= cfg->col_push;
            disp[0] += push_l[0]; disp[1] += push_l[1]; disp[2] += push_l[2];
            soft_clamp_vec3(disp, limits);
            double pl_n = v3_norm(push_l);
            if (pl_n > 1e-6) {
                double pn[3] = { push_l[0] / pl_n, push_l[1] / pl_n, push_l[2] / pl_n };
                double vn = v3_dot(vel, pn);
                if (vn < 0.0) {
                    vel[0] -= pn[0] * vn; vel[1] -= pn[1] * vn; vel[2] -= pn[2] * vn;
                }
            }
            mat3_vec(rot_ortho, disp, rot_disp);
            cw[0] = anchor_pos[0] + rot_disp[0];
            cw[1] = anchor_pos[1] + rot_disp[1];
            cw[2] = anchor_pos[2] + rot_disp[2];
        }
    }
    memcpy(world_center, cw, 3 * sizeof(double));

    double dyn[3] = { disp[0] - eq_disp[0], disp[1] - eq_disp[1], disp[2] - eq_disp[2] };
    double vert_sign = (rot_ortho[6 + vert_axis] < 0.0) ? -1.0 : 1.0;
    double vert_delta = (dyn[vert_axis] * vert_sign) / (cfg->lim_vert > 0.005 ? cfg->lim_vert : 0.005);
    double stretch_drv = (dyn[1] / (cfg->lim_out > 0.005 ? cfg->lim_out : 0.005)) * 0.65 - vert_delta * 0.45;
    double sy = clamp_d(1.0 + cfg->squash_strength * 0.24 * stretch_drv, cfg->max_squish, cfg->max_stretch);
    double s_rad = cfg->vol_preserve ? (1.0 / sqrt(sy > 0.2 ? sy : 0.2)) : 1.0;

    double m = clamp_d(cfg->effective_mix, 0.0, 1.0);
    out_loc[0] = disp[0] * m; out_loc[1] = disp[1] * m; out_loc[2] = disp[2] * m;
    double rx = ang[0] * m, rz = ang[1] * m;
    double cx = cos(0.5 * rx), sx = sin(0.5 * rx);
    double cz = cos(0.5 * rz), sz = sin(0.5 * rz);
    double qs[4] = { cz * cx, cz * sx, sz * sx, sz * cx };
    if (qs[0] * prev_quat[0] + qs[1] * prev_quat[1] + qs[2] * prev_quat[2] + qs[3] * prev_quat[3] < 0.0) {
        qs[0] = -qs[0]; qs[1] = -qs[1]; qs[2] = -qs[2]; qs[3] = -qs[3];
    }
    memcpy(prev_quat, qs, 4 * sizeof(double));
    memcpy(out_quat, qs, 4 * sizeof(double));
    double os_rad = 1.0 + (s_rad - 1.0) * m;
    double os_y   = 1.0 + (sy - 1.0) * m;
    out_scale[0] = os_rad; out_scale[1] = os_y; out_scale[2] = os_rad;
}
