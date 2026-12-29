import java.util.*;
import com.comsol.model.*;
import com.comsol.model.util.*;

/**
 * Pure cross-platform single-class COMSOL batch tool (NO inner classes) to compare
 * ACTUAL physical fields (u, v, w, p, k, om, c) and domain volume integrals between
 * two .mph files at specified solution frame numbers.
 *
 * Arguments (key=value only, never leading '-'):
 *   in_a=<fileA.mph>
 *   solnum_a=<int or last>
 *   in_b=<fileB.mph>
 *   solnum_b=<int or last>
 *   sol=<solution_tag>                  (default: sol3)
 *   extra_b=<comma solnums or none>     (default: none; e.g. 2,3)
 */
public class CheckPhysicalContinuity {
    private static final String[] PT_VARS = {"u", "v", "w", "p", "k", "om", "c"};
    private static final String[] IV_EXPRS = {
        "1", "u", "v", "w", "p", "k", "om", "c",
        "u^2+v^2+w^2", "p^2", "k^2", "om^2", "c^2"
    };
    private static final double[] XS = {-8.0, -2.0, 0.0, 4.0, 12.0};
    private static final double[] YS = {-4.0, 0.0, 4.0};
    private static final double[] ZS = {-2.0, -1.0, 0.0, 2.0, 6.0};

    private static Map<String, String> parseArgs(String[] args) {
        Map<String, String> m = new LinkedHashMap<>();
        for (String a : args) {
            int eq = a.indexOf('=');
            if (eq <= 0) throw new IllegalArgumentException("Expected key=value, got: " + a);
            m.put(a.substring(0, eq).trim().toLowerCase(Locale.ROOT), a.substring(eq + 1));
        }
        return m;
    }

    private static String jsonEscape(String s) {
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\') sb.append("\\\\");
            else if (c == '"') sb.append("\\\"");
            else if (c == '\n') sb.append("\\n");
            else if (c == '\r') sb.append("\\r");
            else if (c == '\t') sb.append("\\t");
            else if (c < 32) sb.append(String.format("\\u%04x", (int) c));
            else sb.append(c);
        }
        sb.append("\"");
        return sb.toString();
    }

    private static String fmt(double v) {
        if (!Double.isFinite(v)) return "null";
        return String.format(Locale.ROOT, "%.12g", v);
    }

    private static double[] flat(double[][] r, int n) {
        double[] out = new double[n];
        if (r.length == 1 && r[0].length == n) {
            return r[0].clone();
        }
        if (r.length == n && r[0].length >= 1) {
            for (int i = 0; i < n; i++) out[i] = r[i][r[i].length - 1];
            return out;
        }
        throw new IllegalStateException("Unexpected EvalPoint shape "
                + r.length + " x " + (r.length > 0 ? r[0].length : 0) + " for n=" + n);
    }

    private static int resolveSolnum(String spec, int nFrames) {
        if ("last".equalsIgnoreCase(spec.trim())) return nFrames;
        int s = Integer.parseInt(spec.trim());
        if (s < 1 || s > nFrames) {
            throw new IllegalArgumentException("solnum out of range: " + s + " not in [1," + nFrames + "]");
        }
        return s;
    }

    private static String ensureDataset(Model model, String solTag) {
        for (String tag : model.result().dataset().tags()) {
            DatasetFeature ds = model.result().dataset(tag);
            if ("Solution".equals(ds.getType())) {
                try {
                    if (solTag.equals(ds.getString("solution"))) return tag;
                } catch (Throwable ignore) {}
            }
        }
        String dsTag = "hdchk_ds";
        if (Arrays.asList(model.result().dataset().tags()).contains(dsTag)) {
            model.result().dataset().remove(dsTag);
        }
        DatasetFeature ds = model.result().dataset().create(dsTag, "Solution");
        ds.set("solution", solTag);
        return dsTag;
    }

    // Returns LinkedHashMap<solnum, Object[]{Integer solnum, Double t, double[][] pts, double[] ivs, int[] uLen, double[] uStats}>
    private static Map<Integer, Object[]> evalModel(
            String modelTag, String path, String solTag, String mainSpec, int[] extras) throws Exception {
        System.out.println("PHYS loading " + modelTag + " = " + path);
        Model model = ModelUtil.loadCopy(modelTag, path);
        try {
            SolverSequence sol = model.sol(solTag);
            if (sol.isEmpty()) throw new IllegalStateException("Empty solution: " + solTag);
            double[] pvals = sol.getPVals();
            int nFrames = pvals.length;
            int mainIdx = resolveSolnum(mainSpec, nFrames);

            List<Integer> list = new ArrayList<>();
            list.add(mainIdx);
            if (extras != null) {
                for (int e : extras) {
                    if (e >= 1 && e <= nFrames && !list.contains(e)) list.add(e);
                }
            }

            String dset = ensureDataset(model, solTag);
            int nPts = XS.length * YS.length * ZS.length;
            StringBuilder px = new StringBuilder(), py = new StringBuilder(), pz = new StringBuilder();
            int idx = 0;
            for (double y : YS) {
                for (double x : XS) {
                    for (double z : ZS) {
                        if (idx > 0) { px.append(' '); py.append(' '); pz.append(' '); }
                        px.append(x); py.append(y); pz.append(z);
                        idx++;
                    }
                }
            }

            String cpTag = "hdchk_pts";
            if (Arrays.asList(model.result().dataset().tags()).contains(cpTag)) {
                model.result().dataset().remove(cpTag);
            }
            DatasetFeature cp = model.result().dataset().create(cpTag, "CutPoint3D");
            cp.set("data", dset);
            cp.set("pointx", px.toString());
            cp.set("pointy", py.toString());
            cp.set("pointz", pz.toString());

            String epTag = "hdchk_ep";
            if (Arrays.asList(model.result().numerical().tags()).contains(epTag)) {
                model.result().numerical().remove(epTag);
            }
            NumericalFeature ep = model.result().numerical().create(epTag, "EvalPoint");
            ep.set("data", cpTag);

            String ivTag = "hdchk_iv";
            if (Arrays.asList(model.result().numerical().tags()).contains(ivTag)) {
                model.result().numerical().remove(ivTag);
            }
            NumericalFeature iv = model.result().numerical().create(ivTag, "IntVolume");
            iv.set("data", dset);
            iv.selection().all();

            Map<Integer, Object[]> out = new LinkedHashMap<>();
            for (int sn : list) {
                double t = pvals[sn - 1];
                double[][] pts = new double[PT_VARS.length][];
                double[] ivs = new double[IV_EXPRS.length];

                ep.set("looplevelinput", new String[]{"manual"});
                ep.set("looplevel", new String[]{String.valueOf(sn)});
                for (int v = 0; v < PT_VARS.length; v++) {
                    ep.set("expr", new String[]{PT_VARS[v]});
                    pts[v] = flat(ep.getReal(), nPts);
                }

                iv.set("looplevelinput", new String[]{"manual"});
                iv.set("looplevel", new String[]{String.valueOf(sn)});
                for (int e = 0; e < IV_EXPRS.length; e++) {
                    iv.set("expr", new String[]{IV_EXPRS[e]});
                    double[][] r = iv.getReal();
                    ivs[e] = r[0][r[0].length - 1];
                }

                double[] u = sol.getU(sn);
                double sumSq = 0.0, sum = 0.0, min = Double.POSITIVE_INFINITY, max = Double.NEGATIVE_INFINITY;
                for (double val : u) {
                    sumSq += val * val;
                    sum += val;
                    if (val < min) min = val;
                    if (val > max) max = val;
                }
                double[] uStats = new double[]{Math.sqrt(sumSq), min, max, sum};
                out.put(sn, new Object[]{sn, t, pts, ivs, u.length, uStats});
                System.out.println("PHYS evaluated " + modelTag + " solnum=" + sn + " t=" + t
                        + " uLen=" + u.length + " uL2=" + fmt(uStats[0]));
            }
            return out;
        } finally {
            ModelUtil.remove(modelTag);
        }
    }

    public static void main(String[] args) throws Exception {
        Map<String, String> cfg = parseArgs(args);
        String inA = cfg.get("in_a");
        String inB = cfg.get("in_b");
        if (inA == null || inB == null) {
            throw new IllegalArgumentException("Required: in_a=<fileA> in_b=<fileB>");
        }
        String specA = cfg.getOrDefault("solnum_a", "last");
        String specB = cfg.getOrDefault("solnum_b", "last");
        String solTag = cfg.getOrDefault("sol", "sol3");
        String extraBStr = cfg.getOrDefault("extra_b", "none");

        int[] extrasB = null;
        if (!"none".equalsIgnoreCase(extraBStr) && !extraBStr.trim().isEmpty()) {
            String[] parts = extraBStr.split(",");
            extrasB = new int[parts.length];
            for (int i = 0; i < parts.length; i++) extrasB[i] = Integer.parseInt(parts[i].trim());
        }

        Map<Integer, Object[]> resA = evalModel("ModA", inA, solTag, specA, null);
        Object[] feA = resA.values().iterator().next();

        Map<Integer, Object[]> resB = evalModel("ModB", inB, solTag, specB, extrasB);
        Object[] feB = resB.values().iterator().next();

        int snA = (Integer) feA[0];
        double tA = (Double) feA[1];
        double[][] ptsA = (double[][]) feA[2];
        double[] ivsA = (double[]) feA[3];
        int uLenA = (Integer) feA[4];
        double[] uStA = (double[]) feA[5];

        int snB = (Integer) feB[0];
        double tB = (Double) feB[1];
        double[][] ptsB = (double[][]) feB[2];
        double[] ivsB = (double[]) feB[3];
        int uLenB = (Integer) feB[4];
        double[] uStB = (double[]) feB[5];

        StringBuilder ptJson = new StringBuilder("{");
        boolean allPass = true;
        int minFinite = Integer.MAX_VALUE;
        for (int v = 0; v < PT_VARS.length; v++) {
            double[] a = ptsA[v];
            double[] b = ptsB[v];
            int finite = 0;
            int maskMismatch = 0;
            double maxAbs = 0.0;
            double diffSq = 0.0;
            double refSq = 0.0;
            for (int i = 0; i < a.length; i++) {
                boolean fa = Double.isFinite(a[i]);
                boolean fb = Double.isFinite(b[i]);
                if (fa != fb) { maskMismatch++; continue; }
                if (!fa) continue;
                finite++;
                double d = b[i] - a[i];
                double ad = Math.abs(d);
                if (ad > maxAbs) maxAbs = ad;
                diffSq += d * d;
                refSq += a[i] * a[i];
            }
            if (finite < minFinite) minFinite = finite;
            double relL2 = refSq > 0.0 ? Math.sqrt(diffSq / refSq) : Math.sqrt(diffSq);
            if (maskMismatch > 0 || finite < 50 || relL2 > 1e-6) allPass = false;
            if (v > 0) ptJson.append(",");
            ptJson.append(jsonEscape(PT_VARS[v])).append(":{")
                    .append("\"finite\":").append(finite)
                    .append(",\"mask_mismatch\":").append(maskMismatch)
                    .append(",\"max_abs_diff\":").append(fmt(maxAbs))
                    .append(",\"rel_l2_diff\":").append(fmt(relL2))
                    .append("}");
        }
        ptJson.append("}");

        StringBuilder ivJson = new StringBuilder("{");
        for (int e = 0; e < IV_EXPRS.length; e++) {
            double va = ivsA[e];
            double vb = ivsB[e];
            double rel = Math.abs(vb - va) / Math.max(Math.abs(va), 1e-12);
            if (!Double.isFinite(va) || !Double.isFinite(vb) || rel > 1e-6) allPass = false;
            if (e > 0) ivJson.append(",");
            ivJson.append(jsonEscape(IV_EXPRS[e])).append(":{")
                    .append("\"a\":").append(fmt(va))
                    .append(",\"b\":").append(fmt(vb))
                    .append(",\"rel_diff\":").append(fmt(rel))
                    .append("}");
        }
        ivJson.append("}");

        StringBuilder extraJson = new StringBuilder("[");
        boolean firstEx = true;
        for (Object[] fe : resB.values()) {
            if (fe == feB) continue;
            if (!firstEx) extraJson.append(",");
            firstEx = false;
            int sn = (Integer) fe[0];
            double t = (Double) fe[1];
            double[] ivs = (double[]) fe[3];
            double[] uSt = (double[]) fe[5];
            extraJson.append("{\"solnum\":").append(sn)
                    .append(",\"t\":").append(fmt(t))
                    .append(",\"u_l2\":").append(fmt(uSt[0]))
                    .append(",\"ivs\":{");
            for (int e = 0; e < IV_EXPRS.length; e++) {
                if (e > 0) extraJson.append(",");
                extraJson.append(jsonEscape(IV_EXPRS[e])).append(":").append(fmt(ivs[e]));
            }
            extraJson.append("}}");
        }
        extraJson.append("]");

        String out = "{"
                + "\"status\":\"SUCCESS\""
                + ",\"all_pass\":" + allPass
                + ",\"in_a\":" + jsonEscape(inA)
                + ",\"solnum_a\":" + snA
                + ",\"t_a\":" + fmt(tA)
                + ",\"in_b\":" + jsonEscape(inB)
                + ",\"solnum_b\":" + snB
                + ",\"t_b\":" + fmt(tB)
                + ",\"raw_u_a\":{\"len\":" + uLenA + ",\"l2\":" + fmt(uStA[0])
                + ",\"min\":" + fmt(uStA[1]) + ",\"max\":" + fmt(uStA[2]) + ",\"sum\":" + fmt(uStA[3]) + "}"
                + ",\"raw_u_b\":{\"len\":" + uLenB + ",\"l2\":" + fmt(uStB[0])
                + ",\"min\":" + fmt(uStB[1]) + ",\"max\":" + fmt(uStB[2]) + ",\"sum\":" + fmt(uStB[3]) + "}"
                + ",\"min_finite_pts\":" + minFinite
                + ",\"pt_diffs\":" + ptJson
                + ",\"iv_diffs\":" + ivJson
                + ",\"extra_b\":" + extraJson
                + "}";
        System.out.println("<<<PHYS_JSON>>>" + out + "<<<END_PHYS_JSON>>>");
    }
}
