import com.comsol.model.*;
import com.comsol.model.util.*;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * COMSOL 5.5 Core Java API Bridge (Java 7 source syntax for Eclipse JDT 3.8.2 -1.7).
 *
 * Provides inspect-api, inspect-model, update-param, run-study, and delegates
 * universal catalog/workflow/node/evaluation/export commands to UniversalWorkflowBridge55.
 */
public class ComsolBridge55 {

    private static final String JSON_START = "<<<JSON_START>>>";
    private static final String JSON_END = "<<<JSON_END>>>";

    public static void main(String[] args) {
        if (args == null || args.length == 0) {
            outputError("API_UNSUPPORTED", "No command provided", "");
            return;
        }

        String command = args[0];

        try {
            if ("inspect-api".equals(command)) {
                handleInspectApi();
            } else if ("inspect-model".equals(command)) {
                if (args.length < 2) {
                    outputError("INVALID_PARAMETER", "Missing model path for inspect-model", "");
                    return;
                }
                handleInspectModel(args[1]);
            } else if ("update-param".equals(command)) {
                if (args.length < 5) {
                    outputError(
                        "INVALID_PARAMETER",
                        "Usage: update-param <modelPath> <outputPath> <paramName> <paramExpr> [paramDescr]",
                        ""
                    );
                    return;
                }
                String descr = (args.length >= 6) ? args[5] : "";
                handleUpdateParam(args[1], args[2], args[3], args[4], descr);
            } else if ("run-study".equals(command)) {
                if (args.length < 4) {
                    outputError(
                        "INVALID_PARAMETER",
                        "Usage: run-study <modelPath> <outputPath> <studyTag> [tlistOverride] [rtolOverride] [maxstepOverride]",
                        ""
                    );
                    return;
                }
                String tlist = (args.length >= 5) ? args[4] : "";
                String rtol = (args.length >= 6) ? args[5] : "";
                String maxstep = (args.length >= 7) ? args[6] : "";
                handleRunStudy(args[1], args[2], args[3], tlist, rtol, maxstep);
            } else if ("discover-catalog".equals(command)) {
                String opts = (args.length >= 2) ? args[1] : "";
                UniversalWorkflowBridge55.handleDiscoverCatalog(opts);
            } else if ("inspect-interface".equals(command)) {
                if (args.length < 2) {
                    outputError("INVALID_PARAMETER", "Usage: inspect-interface <base64:queryJson>", "");
                    return;
                }
                UniversalWorkflowBridge55.handleInspectInterface(args[1]);
            } else if ("create-model".equals(command)) {
                if (args.length != 3) {
                    outputError("INVALID_PARAMETER", "Usage: create-model <outputMphPath> <base64:specJson>", "");
                    return;
                }
                UniversalWorkflowBridge55.handleCreateModel(args[1], args[2]);
            } else if ("run-workflow".equals(command)) {
                if (args.length != 4) {
                    outputError(
                        "INVALID_PARAMETER",
                        "Usage: run-workflow <sourceMphOrDash> <outputMphOrDash> <base64:workflowJson>",
                        ""
                    );
                    return;
                }
                UniversalWorkflowBridge55.handleRunWorkflow(args[1], args[2], args[3]);
            } else if ("inspect-node".equals(command)) {
                if (args.length != 3) {
                    outputError("INVALID_PARAMETER", "Usage: inspect-node <modelPath> <base64:targetJson>", "");
                    return;
                }
                UniversalWorkflowBridge55.handleInspectNode(args[1], args[2]);
            } else if ("eval-expressions".equals(command)) {
                if (args.length != 3) {
                    outputError("INVALID_PARAMETER", "Usage: eval-expressions <modelPath> <base64:evalSpecJson>", "");
                    return;
                }
                UniversalWorkflowBridge55.handleEvalExpressions(args[1], args[2]);
            } else if ("export-to-java".equals(command)) {
                if (args.length != 3) {
                    outputError("INVALID_PARAMETER", "Usage: export-to-java <modelPath> <outputJavaPath>", "");
                    return;
                }
                UniversalWorkflowBridge55.handleExportToJava(args[1], args[2]);
            } else if ("export-image".equals(command)) {
                if (args.length != 3) {
                    outputError("INVALID_PARAMETER", "Usage: export-image <modelPath> <base64:imageSpecJson>", "");
                    return;
                }
                UniversalWorkflowBridge55.handleExportImage(args[1], args[2]);
            } else {
                outputError("API_UNSUPPORTED", "Unknown command: " + command, "");
            }
        } catch (Throwable t) {
            outputError(
                "COMSOL_CONNECTION_FAILED",
                "Unexpected exception: " + t.getMessage(),
                getStackTrace(t)
            );
        }
    }

    private static void handleInspectApi() {
        StringBuilder sb = new StringBuilder();
        sb.append("{\n");
        sb.append("  \"status\": \"SUCCESS\",\n");
        sb.append("  \"operation\": \"inspect_api\",\n");
        sb.append("  \"comsol_version\": ").append(quote(ModelUtil.getComsolVersion())).append(",\n");
        sb.append("  \"api_specification\": {\n");
        sb.append("    \"entry_point\": \"com.comsol.model.util.ModelUtil\",\n");
        sb.append("    \"java_source_level\": \"1.7\",\n");
        sb.append("    \"supported_methods\": [\n");
        sb.append("      {\"method\": \"ModelUtil.loadCopy(tag, path)\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (ModelUtil)\"},\n");
        sb.append("      {\"method\": \"ModelUtil.getComsolVersion()\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (ModelUtil)\"},\n");
        sb.append("      {\"method\": \"model.param().varnames()\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Parameters)\"},\n");
        sb.append("      {\"method\": \"model.param().get(name)\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Parameters)\"},\n");
        sb.append("      {\"method\": \"model.param().set(name, expr)\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Parameters)\"},\n");
        sb.append("      {\"method\": \"model.param().evaluate(name)\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Parameters)\"},\n");
        sb.append("      {\"method\": \"model.param().evaluateUnit(name)\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Parameters)\"},\n");
        sb.append("      {\"method\": \"model.component().tags()\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (ModelNode)\"},\n");
        sb.append("      {\"method\": \"model.study(tag).run()\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Study)\"},\n");
        sb.append("      {\"method\": \"model.save(path)\", \"doc\": \"COMSOL 5.5 Programming Reference Manual (Model)\"}\n");
        sb.append("    ]\n");
        sb.append("  }\n");
        sb.append("}\n");
        emitResult(sb.toString());
    }

    private static void handleInspectModel(String modelPath) {
        Model model;
        try {
            ModelUtil.clear();
            model = ModelUtil.loadCopy("Model", modelPath);
        } catch (Throwable t) {
            String msg = t.getMessage() != null ? t.getMessage() : "";
            String lower = msg.toLowerCase();
            if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                outputError("MODEL_NOT_FOUND", "Target model file not found: " + modelPath, getStackTrace(t));
            } else {
                outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, getStackTrace(t));
            }
            return;
        }

        try {
            StringBuilder sb = new StringBuilder();
            sb.append("{\n");
            sb.append("  \"status\": \"SUCCESS\",\n");
            sb.append("  \"operation\": \"inspect_model\",\n");
            sb.append("  \"model_path\": ").append(quote(modelPath)).append(",\n");
            sb.append("  \"model_tag\": ").append(quote(model.tag())).append(",\n");
            sb.append("  \"comsol_version\": ").append(quote(ModelUtil.getComsolVersion())).append(",\n");

            sb.append("  \"parameters\": {\n");
            ModelParam param = model.param();
            String[] varnames = param.varnames();
            for (int i = 0; i < varnames.length; i++) {
                String v = varnames[i];
                String expr = param.get(v);
                Double val = null;
                try {
                    val = Double.valueOf(param.evaluate(v));
                } catch (Exception ignored) {}
                String unit = "";
                try {
                    unit = param.evaluateUnit(v);
                } catch (Exception ignored) {}
                String desc = param.descr(v);

                sb.append("    ").append(quote(v)).append(": {\n");
                sb.append("      \"expr\": ").append(quote(expr)).append(",\n");
                sb.append("      \"value\": ").append(val == null ? "null" : val.toString()).append(",\n");
                sb.append("      \"unit\": ").append(quote(unit)).append(",\n");
                sb.append("      \"description\": ").append(quote(desc != null ? desc : "")).append("\n");
                sb.append("    }").append(i < varnames.length - 1 ? "," : "").append("\n");
            }
            sb.append("  },\n");

            sb.append("  \"components\": [\n");
            String[] ctags = model.component().tags();
            for (int i = 0; i < ctags.length; i++) {
                String ctag = ctags[i];
                ModelNode comp = model.component(ctag);
                sb.append("    {\n");
                sb.append("      \"tag\": ").append(quote(ctag)).append(",\n");
                sb.append("      \"label\": ").append(quote(comp.label())).append(",\n");

                sb.append("      \"geometries\": [\n");
                String[] gtags = comp.geom().tags();
                for (int j = 0; j < gtags.length; j++) {
                    String gtag = gtags[j];
                    GeomSequence geom = comp.geom(gtag);
                    sb.append("        {\n");
                    sb.append("          \"tag\": ").append(quote(gtag)).append(",\n");
                    sb.append("          \"sdim\": ").append(geom.getSDim()).append(",\n");
                    sb.append("          \"features\": ").append(stringArrayToJson(geom.feature().tags())).append(",\n");
                    sb.append("          \"boundary_geometry\": ").append(boundaryGeometryJson(geom, gtag, "          ")).append("\n");
                    sb.append("        }").append(j < gtags.length - 1 ? "," : "").append("\n");
                }
                sb.append("      ],\n");

                sb.append("      \"meshes\": [\n");
                String[] mtags = comp.mesh().tags();
                for (int j = 0; j < mtags.length; j++) {
                    String mtag = mtags[j];
                    MeshSequence mesh = comp.mesh(mtag);
                    sb.append("        {\n");
                    sb.append("          \"tag\": ").append(quote(mtag)).append(",\n");
                    sb.append("          \"sdim\": ").append(mesh.getSDim()).append(",\n");
                    sb.append("          \"is_complete\": ").append(mesh.isComplete()).append(",\n");
                    sb.append("          \"num_elem\": ").append(mesh.getNumElem()).append(",\n");
                    sb.append("          \"num_vertex\": ").append(mesh.getNumVertex()).append(",\n");
                    sb.append("          \"features\": ").append(stringArrayToJson(mesh.feature().tags())).append("\n");
                    sb.append("        }").append(j < mtags.length - 1 ? "," : "").append("\n");
                }
                sb.append("      ],\n");

                sb.append("      \"physics\": [\n");
                String[] ptags = comp.physics().tags();
                for (int j = 0; j < ptags.length; j++) {
                    String ptag = ptags[j];
                    Object phys = comp.physics(ptag);
                    String plabel = invokeStringMethod(phys, "label");
                    String ptype = invokeStringMethod(phys, "getType");

                    sb.append("        {\n");
                    sb.append("          \"tag\": ").append(quote(ptag)).append(",\n");
                    sb.append("          \"label\": ").append(quote(plabel)).append(",\n");
                    sb.append("          \"type\": ").append(quote(ptype)).append(",\n");
                    sb.append("          \"features\": [\n");

                    try {
                        Object featList = phys.getClass().getMethod("feature").invoke(phys);
                        String[] ftags = (String[]) featList.getClass().getMethod("tags").invoke(featList);
                        for (int k = 0; k < ftags.length; k++) {
                            String ftag = ftags[k];
                            Object feat = phys.getClass().getMethod("feature", String.class).invoke(phys, ftag);
                            String flabel = invokeStringMethod(feat, "label");
                            String ftype = invokeStringMethod(feat, "getType");
                            int[] entities = new int[0];
                            try {
                                Object sel = feat.getClass().getMethod("selection").invoke(feat);
                                try {
                                    entities = (int[]) sel.getClass().getMethod("inputEntities").invoke(sel);
                                } catch (Exception e1) {
                                    try {
                                        int sdimSel = ((Integer) sel.getClass().getMethod("inputDimension").invoke(sel)).intValue();
                                        entities = (int[]) sel.getClass().getMethod("entities", int.class).invoke(sel, Integer.valueOf(sdimSel));
                                    } catch (Exception e2) {
                                        entities = (int[]) sel.getClass().getMethod("entities").invoke(sel);
                                    }
                                }
                            } catch (Exception ignored) {}

                            sb.append("            {\n");
                            sb.append("              \"tag\": ").append(quote(ftag)).append(",\n");
                            sb.append("              \"label\": ").append(quote(flabel)).append(",\n");
                            sb.append("              \"type\": ").append(quote(ftype)).append(",\n");
                            sb.append("              \"selection_entities\": ").append(intArrayToJson(entities)).append("\n");
                            sb.append("            }").append(k < ftags.length - 1 ? "," : "").append("\n");
                        }
                    } catch (Exception ignored) {}
                    sb.append("          ]\n");
                    sb.append("        }").append(j < ptags.length - 1 ? "," : "").append("\n");
                }
                sb.append("      ],\n");

                sb.append("      \"materials\": [\n");
                String[] matTags = comp.material().tags();
                for (int j = 0; j < matTags.length; j++) {
                    String matTag = matTags[j];
                    String mlabel = comp.material(matTag).label();
                    sb.append("        {\n");
                    sb.append("          \"tag\": ").append(quote(matTag)).append(",\n");
                    sb.append("          \"label\": ").append(quote(mlabel)).append("\n");
                    sb.append("        }").append(j < matTags.length - 1 ? "," : "").append("\n");
                }
                sb.append("      ]\n");

                sb.append("    }").append(i < ctags.length - 1 ? "," : "").append("\n");
            }
            sb.append("  ],\n");

            sb.append("  \"studies\": [\n");
            String[] stags = model.study().tags();
            for (int i = 0; i < stags.length; i++) {
                String stag = stags[i];
                Study study = model.study(stag);
                sb.append("    {\n");
                sb.append("      \"tag\": ").append(quote(stag)).append(",\n");
                sb.append("      \"label\": ").append(quote(study.label())).append(",\n");
                sb.append("      \"features\": [\n");
                String[] ftags = study.feature().tags();
                for (int j = 0; j < ftags.length; j++) {
                    String ftag = ftags[j];
                    StudyFeature sfeat = study.feature(ftag);
                    sb.append("        {\n");
                    sb.append("          \"tag\": ").append(quote(ftag)).append(",\n");
                    sb.append("          \"label\": ").append(quote(sfeat.label())).append(",\n");
                    sb.append("          \"type\": ").append(quote(sfeat.getType())).append(",\n");
                    sb.append("          \"properties\": {\n");
                    try {
                        String[] props = sfeat.properties();
                        for (int p = 0; p < props.length; p++) {
                            String prop = props[p];
                            String val = "";
                            try {
                                val = sfeat.getString(prop);
                            } catch (Throwable t1) {
                                try {
                                    val = Arrays.toString(sfeat.getStringArray(prop));
                                } catch (Throwable t2) {}
                            }
                            sb.append("            ").append(quote(prop)).append(": ").append(quote(val != null ? val : ""))
                              .append(p < props.length - 1 ? "," : "").append("\n");
                        }
                    } catch (Throwable ignored) {}
                    sb.append("          }\n");
                    sb.append("        }").append(j < ftags.length - 1 ? "," : "").append("\n");
                }
                sb.append("      ]\n");
                sb.append("    }").append(i < stags.length - 1 ? "," : "").append("\n");
            }
            sb.append("  ],\n");

            sb.append("  \"solvers\": [\n");
            String[] solTags = model.sol().tags();
            for (int i = 0; i < solTags.length; i++) {
                String solTag = solTags[i];
                SolverSequence sol = model.sol(solTag);
                sb.append("    {\n");
                sb.append("      \"tag\": ").append(quote(solTag)).append(",\n");
                sb.append("      \"label\": ").append(quote(sol.label())).append(",\n");
                sb.append("      \"feature_tags\": ").append(stringArrayToJson(sol.feature().tags())).append(",\n");
                sb.append("      \"features\": [\n");
                String[] sftags = sol.feature().tags();
                for (int k = 0; k < sftags.length; k++) {
                    String sftag = sftags[k];
                    SolverFeature sfeat = sol.feature(sftag);
                    sb.append("        {\n");
                    sb.append("          \"tag\": ").append(quote(sftag)).append(",\n");
                    sb.append("          \"type\": ").append(quote(sfeat.getType())).append(",\n");
                    sb.append("          \"label\": ").append(quote(sfeat.label())).append(",\n");
                    sb.append("          \"properties\": {\n");
                    try {
                        String[] props = sfeat.properties();
                        for (int p = 0; p < props.length; p++) {
                            String prop = props[p];
                            String val = "";
                            try {
                                val = sfeat.getString(prop);
                            } catch (Throwable t1) {
                                try {
                                    val = Arrays.toString(sfeat.getStringArray(prop));
                                } catch (Throwable t2) {}
                            }
                            sb.append("            ").append(quote(prop)).append(": ").append(quote(val != null ? val : ""))
                              .append(p < props.length - 1 ? "," : "").append("\n");
                        }
                    } catch (Throwable ignored) {}
                    sb.append("          }\n");
                    sb.append("        }").append(k < sftags.length - 1 ? "," : "").append("\n");
                }
                sb.append("      ]\n");
                sb.append("    }").append(i < solTags.length - 1 ? "," : "").append("\n");
            }
            sb.append("  ],\n");

            sb.append("  \"datasets\": [\n");
            String[] dtags = model.result().dataset().tags();
            for (int i = 0; i < dtags.length; i++) {
                String dtag = dtags[i];
                DatasetFeature dset = model.result().dataset(dtag);
                String dtype = dset.getType();
                String label = "";
                try { label = dset.label(); } catch (Throwable ignored) {}
                String sol = "";
                try { sol = dset.getString("solution"); } catch (Throwable ignored) {}
                String dataSrc = "";
                try { dataSrc = dset.getString("data"); } catch (Throwable ignored) {}
                sb.append("    {\n");
                sb.append("      \"tag\": ").append(quote(dtag)).append(",\n");
                sb.append("      \"type\": ").append(quote(dtype)).append(",\n");
                sb.append("      \"label\": ").append(quote(label)).append(",\n");
                sb.append("      \"solution\": ").append(quote(sol)).append(",\n");
                sb.append("      \"data\": ").append(quote(dataSrc)).append("\n");
                sb.append("    }").append(i < dtags.length - 1 ? "," : "").append("\n");
            }
            sb.append("  ]\n");
            sb.append("}\n");

            emitResult(sb.toString());
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    private static void handleUpdateParam(String modelPath, String outputPath, String paramName, String paramExpr, String descr) {
        if (modelPath.equalsIgnoreCase(outputPath)) {
            outputError("MODEL_VALIDATION_FAILED", "Refusing to overwrite baseline model: source and output path are identical", "");
            return;
        }

        Model model;
        try {
            ModelUtil.clear();
            model = ModelUtil.loadCopy("Model", modelPath);
        } catch (Throwable t) {
            String msg = t.getMessage() != null ? t.getMessage() : "";
            String lower = msg.toLowerCase();
            if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                outputError("MODEL_NOT_FOUND", "Source model file not found: " + modelPath, getStackTrace(t));
            } else {
                outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, getStackTrace(t));
            }
            return;
        }

        try {
            ModelParam param = model.param();
            boolean paramExists = false;
            for (String v : param.varnames()) {
                if (v.equals(paramName)) {
                    paramExists = true;
                    break;
                }
            }
            if (!paramExists) {
                outputError("NODE_NOT_FOUND", "Parameter does not exist in model: " + paramName, "Available: " + Arrays.toString(param.varnames()));
                return;
            }

            String oldExpr = param.get(paramName);
            Double oldValue = null;
            try { oldValue = Double.valueOf(param.evaluate(paramName)); } catch (Exception ignored) {}
            String oldUnit = "";
            try { oldUnit = param.evaluateUnit(paramName); } catch (Exception ignored) {}

            try {
                if (descr != null && !descr.isEmpty()) {
                    param.set(paramName, paramExpr, descr);
                } else {
                    param.set(paramName, paramExpr);
                }
            } catch (Throwable t) {
                outputError("INVALID_PARAMETER", "Failed to set parameter " + paramName + " to '" + paramExpr + "': " + t.getMessage(), getStackTrace(t));
                return;
            }

            String readbackExpr = param.get(paramName);
            Double readbackValue = null;
            String readbackUnit = "";
            try {
                readbackValue = Double.valueOf(param.evaluate(paramName));
            } catch (Throwable t) {
                outputError("INVALID_PARAMETER", "Parameter readback evaluation failed for " + paramName + ": " + t.getMessage(), getStackTrace(t));
                return;
            }
            try {
                readbackUnit = param.evaluateUnit(paramName);
            } catch (Throwable t) {
                outputError("INVALID_UNIT", "Parameter unit evaluation failed for " + paramName + ": " + t.getMessage(), getStackTrace(t));
                return;
            }

            if (readbackExpr == null || !readbackExpr.equals(paramExpr)) {
                outputError("MODEL_VALIDATION_FAILED", "Readback expression mismatch: expected '" + paramExpr + "', got '" + readbackExpr + "'", "");
                return;
            }

            try {
                model.save(outputPath);
            } catch (Throwable t) {
                outputError("MODEL_VALIDATION_FAILED", "Failed to save modified model to " + outputPath + ": " + t.getMessage(), getStackTrace(t));
                return;
            }

            StringBuilder sb = new StringBuilder();
            sb.append("{\n");
            sb.append("  \"status\": \"SUCCESS\",\n");
            sb.append("  \"operation\": \"update_parameter\",\n");
            sb.append("  \"param_name\": ").append(quote(paramName)).append(",\n");
            sb.append("  \"old_expr\": ").append(quote(oldExpr)).append(",\n");
            sb.append("  \"old_value\": ").append(oldValue == null ? "null" : oldValue.toString()).append(",\n");
            sb.append("  \"old_unit\": ").append(quote(oldUnit)).append(",\n");
            sb.append("  \"new_expr\": ").append(quote(paramExpr)).append(",\n");
            sb.append("  \"readback_value\": ").append(readbackValue == null ? "null" : readbackValue.toString()).append(",\n");
            sb.append("  \"readback_unit\": ").append(quote(readbackUnit)).append(",\n");
            sb.append("  \"source_model\": ").append(quote(modelPath)).append(",\n");
            sb.append("  \"output_model\": ").append(quote(outputPath)).append("\n");
            sb.append("}\n");

            emitResult(sb.toString());
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    private static void handleRunStudy(
        String modelPath,
        String outputPath,
        String studyTag,
        String tlistOverride,
        String rtolOverride,
        String maxstepOverride
    ) {
        if (modelPath.equalsIgnoreCase(outputPath)) {
            outputError("MODEL_VALIDATION_FAILED", "Refusing to overwrite baseline model: source and output path are identical", "");
            return;
        }

        Model model;
        try {
            ModelUtil.clear();
            model = ModelUtil.loadCopy("Model", modelPath);
        } catch (Throwable t) {
            String msg = t.getMessage() != null ? t.getMessage() : "";
            String lower = msg.toLowerCase();
            if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                outputError("MODEL_NOT_FOUND", "Source model file not found: " + modelPath, getStackTrace(t));
            } else {
                outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, getStackTrace(t));
            }
            return;
        }

        try {
            boolean studyFound = false;
            for (String stag : model.study().tags()) {
                if (stag.equals(studyTag)) {
                    studyFound = true;
                    break;
                }
            }
            if (!studyFound) {
                outputError("NODE_NOT_FOUND", "Study '" + studyTag + "' not found in model.", "Available: " + Arrays.toString(model.study().tags()));
                return;
            }

            Study study = model.study(studyTag);
            if (tlistOverride != null && !tlistOverride.trim().isEmpty()) {
                try {
                    study.feature("time").set("tlist", tlistOverride.trim());
                } catch (Throwable t) {
                    outputError("INVALID_PARAMETER", "Failed to apply tlist override '" + tlistOverride + "': " + t.getMessage(), getStackTrace(t));
                    return;
                }
            }

            if (rtolOverride != null && !rtolOverride.trim().isEmpty()) {
                try {
                    study.feature("time").set("rtol", rtolOverride.trim());
                } catch (Throwable t) {
                    outputError("INVALID_PARAMETER", "Failed to apply rtol override '" + rtolOverride + "': " + t.getMessage(), getStackTrace(t));
                    return;
                }
            }

            if (model.sol().tags().length == 0) {
                try {
                    study.createAutoSequences("sol1");
                } catch (Throwable ignored) {}
            }

            List<SolverSequence> targetSolSeqs = new ArrayList<SolverSequence>();
            for (String sTag : model.sol().tags()) {
                SolverSequence s = model.sol(sTag);
                boolean matchesStudy = false;
                try {
                    for (String fTag : s.feature().tags()) {
                        SolverFeature sf = s.feature(fTag);
                        if ("StudyStep".equalsIgnoreCase(sf.getType())) {
                            try {
                                if (studyTag.equals(sf.getString("study"))) {
                                    matchesStudy = true;
                                    break;
                                }
                            } catch (Throwable ignored) {}
                        }
                    }
                } catch (Throwable ignored) {}
                if (matchesStudy) {
                    targetSolSeqs.add(s);
                }
            }
            if (targetSolSeqs.isEmpty() && model.sol().tags().length == 1) {
                targetSolSeqs.add(model.sol(model.sol().tags()[0]));
            }

            for (SolverSequence sSeq : targetSolSeqs) {
                for (String fTag : sSeq.feature().tags()) {
                    SolverFeature feat = sSeq.feature(fTag);
                    if ("Time".equalsIgnoreCase(feat.getType())) {
                        try {
                            if (tlistOverride != null && !tlistOverride.trim().isEmpty()) {
                                feat.set("tlist", tlistOverride.trim());
                            }
                            if (rtolOverride != null && !rtolOverride.trim().isEmpty()) {
                                feat.set("rtol", rtolOverride.trim());
                            }
                            if (maxstepOverride != null && !maxstepOverride.trim().isEmpty()) {
                                feat.set("maxstepconstraintbdf", "const");
                                feat.set("maxstepbdf", maxstepOverride.trim());
                            }
                        } catch (Throwable t) {
                            outputError(
                                "INVALID_PARAMETER",
                                "Failed to apply solver parameter override to " + sSeq.tag() + "/" + fTag + ": " + t.getMessage(),
                                getStackTrace(t)
                            );
                            return;
                        }
                    }
                }
            }

            long tStart = System.currentTimeMillis();
            try {
                study.runNoGen();
            } catch (Throwable t) {
                try {
                    study.run();
                } catch (Throwable t2) {
                    outputError("SOLVER_FAILED", "COMSOL solver execution failed: " + t2.getMessage(), getStackTrace(t2));
                    return;
                }
            }
            long elapsedMs = System.currentTimeMillis() - tStart;

            String[] solTags = model.sol().tags();
            if (solTags.length == 0) {
                outputError("SOLVER_FAILED", "Solver run completed but generated no solution nodes.", "");
                return;
            }

            SolverSequence solSeq = null;
            for (String sTag : solTags) {
                SolverSequence s = model.sol(sTag);
                try {
                    for (String fTag : s.feature().tags()) {
                        SolverFeature sf = s.feature(fTag);
                        if ("StudyStep".equalsIgnoreCase(sf.getType())) {
                            try {
                                if (studyTag.equals(sf.getString("study"))) {
                                    solSeq = s;
                                    break;
                                }
                            } catch (Throwable ignored) {}
                        }
                    }
                } catch (Throwable ignored) {}
                if (solSeq != null) break;
            }

            if (solSeq == null) {
                for (String sTag : solTags) {
                    SolverSequence s = model.sol(sTag);
                    try {
                        double[] pv = s.getPVals();
                        if (pv != null && pv.length > 0) {
                            solSeq = s;
                            break;
                        }
                    } catch (Throwable ignored) {}
                }
            }
            if (solSeq == null) {
                solSeq = model.sol(solTags[0]);
            }

            double[] pvals = null;
            try {
                pvals = solSeq.getPVals();
            } catch (Throwable ignored) {}

            int numDofs = 0;
            boolean hasNanOrInf = false;
            boolean hasPhysicalField = false;
            try {
                double[] uvec = solSeq.getU(1);
                if (uvec != null && uvec.length > 0) {
                    numDofs = uvec.length;
                    for (double v : uvec) {
                        if (Double.isNaN(v) || Double.isInfinite(v)) {
                            hasNanOrInf = true;
                            break;
                        }
                        if (Math.abs(v) > 1e-12) {
                            hasPhysicalField = true;
                        }
                    }
                }
            } catch (Throwable t) {
                outputError("SOLVER_FAILED", "Failed to retrieve solution field vector: " + t.getMessage(), getStackTrace(t));
                return;
            }

            if (hasNanOrInf) {
                outputError("SOLVER_FAILED", "Solver produced invalid numerical values (NaN or Inf detected in solution vector).", "");
                return;
            }
            if (!hasPhysicalField && numDofs > 0) {
                outputError("SOLVER_FAILED", "Solver produced trivial all-zero field data.", "");
                return;
            }

            String liveRtol = "";
            String liveTimeMethod = "";
            String liveTstepsBdf = "";
            String liveMaxOrder = "";
            String liveMinOrder = "";
            String liveMaxStepConstraint = "";
            String liveMaxStep = "";
            String liveTlist = "";
            try {
                for (String fTag : solSeq.feature().tags()) {
                    SolverFeature feat = solSeq.feature(fTag);
                    if ("Time".equalsIgnoreCase(feat.getType())) {
                        try { liveRtol = feat.getString("rtol"); } catch (Throwable ignored) {}
                        try { liveTimeMethod = feat.getString("timemethod"); } catch (Throwable ignored) {}
                        try { liveTstepsBdf = feat.getString("tstepsbdf"); } catch (Throwable ignored) {}
                        try { liveMaxOrder = feat.getString("maxorder"); } catch (Throwable ignored) {}
                        try { liveMinOrder = feat.getString("minorder"); } catch (Throwable ignored) {}
                        try { liveMaxStepConstraint = feat.getString("maxstepconstraintbdf"); } catch (Throwable ignored) {}
                        try { liveMaxStep = feat.getString("maxstepbdf"); } catch (Throwable ignored) {}
                        try { liveTlist = feat.getString("tlist"); } catch (Throwable ignored) {}
                        break;
                    }
                }
            } catch (Throwable ignored) {}

            try {
                model.save(outputPath);
            } catch (Throwable t) {
                outputError("MODEL_VALIDATION_FAILED", "Failed to save solved model: " + t.getMessage(), getStackTrace(t));
                return;
            }

            int nSteps = (pvals != null) ? pvals.length : 0;
            String timeMinStr = (pvals != null && pvals.length > 0) ? Double.toString(pvals[0]) : "0.0";
            String timeMaxStr = (pvals != null && pvals.length > 0) ? Double.toString(pvals[pvals.length - 1]) : "0.0";

            StringBuilder sb = new StringBuilder();
            sb.append("{\n");
            sb.append("  \"status\": \"SUCCESS\",\n");
            sb.append("  \"operation\": \"run_study\",\n");
            sb.append("  \"study_tag\": ").append(quote(studyTag)).append(",\n");
            sb.append("  \"sol_tag\": ").append(quote(solSeq.tag())).append(",\n");
            sb.append("  \"elapsed_ms\": ").append(elapsedMs).append(",\n");
            sb.append("  \"sol_tags\": ").append(stringArrayToJson(solTags)).append(",\n");
            sb.append("  \"solution_stats\": {\n");
            sb.append("    \"num_dofs\": ").append(numDofs).append(",\n");
            sb.append("    \"num_timesteps\": ").append(nSteps).append(",\n");
            sb.append("    \"time_min\": ").append(timeMinStr).append(",\n");
            sb.append("    \"time_max\": ").append(timeMaxStr).append(",\n");
            sb.append("    \"has_nan_or_inf\": false,\n");
            sb.append("    \"has_physical_field\": ").append(hasPhysicalField).append("\n");
            sb.append("  },\n");
            sb.append("  \"solver_readback\": {\n");
            sb.append("    \"source\": \"LIVE_API_READBACK\",\n");
            sb.append("    \"timemethod\": ").append(quote(liveTimeMethod)).append(",\n");
            sb.append("    \"tstepsbdf\": ").append(quote(liveTstepsBdf)).append(",\n");
            sb.append("    \"maxorder\": ").append(quote(liveMaxOrder)).append(",\n");
            sb.append("    \"minorder\": ").append(quote(liveMinOrder)).append(",\n");
            sb.append("    \"rtol\": ").append(quote(liveRtol)).append(",\n");
            sb.append("    \"maxstepconstraintbdf\": ").append(quote(liveMaxStepConstraint)).append(",\n");
            sb.append("    \"maxstepbdf\": ").append(quote(liveMaxStep)).append(",\n");
            sb.append("    \"tlist\": ").append(quote(liveTlist)).append("\n");
            sb.append("  },\n");
            sb.append("  \"source_model\": ").append(quote(modelPath)).append(",\n");
            sb.append("  \"output_model\": ").append(quote(outputPath)).append("\n");
            sb.append("}\n");

            emitResult(sb.toString());
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    private static final int BOUNDARY_SAMPLES = 17;

    private static double[][] sampleEdge(GeomSequence geom, int b) {
        double[] pr = geom.edgeParamRange(b);
        double[] s = new double[BOUNDARY_SAMPLES];
        for (int i = 0; i < BOUNDARY_SAMPLES; i++) {
            s[i] = pr[0] + (pr[1] - pr[0]) * i / (BOUNDARY_SAMPLES - 1);
        }
        double[][] x = geom.edgeX(b, s);
        if (x == null || x.length != BOUNDARY_SAMPLES || x[0].length != 2) {
            throw new IllegalStateException("edgeX returned unexpected shape for boundary " + b);
        }
        return x;
    }

    private static String boundaryGeometryJson(GeomSequence geom, String gtag, String ind) {
        StringBuilder sb = new StringBuilder();
        try {
            int sdim = geom.getSDim();
            if (sdim != 2) {
                return "{\"available\": false, \"geometry_tag\": " + quote(gtag) + ", \"sdim\": " + sdim
                    + ", \"reason\": \"edge sampling implemented for 2D geometries only\"}";
            }
            boolean rebuilt = false;
            int nb = geom.getNBoundaries();
            if (nb == 0) {
                geom.run();
                rebuilt = true;
                nb = geom.getNBoundaries();
            }
            double[] bb = geom.getBoundingBox();
            int[][] ud = geom.getUpDown();
            sb.append("{\n");
            sb.append(ind).append("  \"available\": true,\n");
            sb.append(ind).append("  \"source\": \"COMSOL GeomSequence live query (getNBoundaries, getBoundingBox, getUpDown, edgeParamRange, edgeX)\",\n");
            sb.append(ind).append("  \"geometry_tag\": ").append(quote(gtag)).append(",\n");
            sb.append(ind).append("  \"geometry_rebuilt_in_memory\": ").append(rebuilt).append(",\n");
            sb.append(ind).append("  \"n_boundaries\": ").append(nb).append(",\n");
            sb.append(ind).append("  \"n_domains\": ").append(geom.getNDomains()).append(",\n");
            sb.append(ind).append("  \"bounding_box\": ").append(doubleArrayToJson(bb)).append(",\n");
            sb.append(ind).append("  \"samples_per_boundary\": ").append(BOUNDARY_SAMPLES).append(",\n");
            sb.append(ind).append("  \"boundaries\": [\n");
            for (int b = 1; b <= nb; b++) {
                double[][] x = sampleEdge(geom, b);
                double xmin = Double.POSITIVE_INFINITY, xmax = Double.NEGATIVE_INFINITY;
                double ymin = Double.POSITIVE_INFINITY, ymax = Double.NEGATIVE_INFINITY;
                double len = 0.0;
                StringBuilder pts = new StringBuilder("[");
                for (int i = 0; i < x.length; i++) {
                    xmin = Math.min(xmin, x[i][0]); xmax = Math.max(xmax, x[i][0]);
                    ymin = Math.min(ymin, x[i][1]); ymax = Math.max(ymax, x[i][1]);
                    if (i > 0) len += Math.hypot(x[i][0] - x[i - 1][0], x[i][1] - x[i - 1][1]);
                    pts.append("[").append(x[i][0]).append(", ").append(x[i][1]).append("]");
                    if (i < x.length - 1) pts.append(", ");
                }
                pts.append("]");
                sb.append(ind).append("    {\"id\": ").append(b)
                  .append(", \"x_range\": [").append(xmin).append(", ").append(xmax).append("]")
                  .append(", \"y_range\": [").append(ymin).append(", ").append(ymax).append("]")
                  .append(", \"length_polyline\": ").append(len)
                  .append(", \"up_domain\": ").append(ud[0][b - 1])
                  .append(", \"down_domain\": ").append(ud[1][b - 1])
                  .append(", \"samples\": ").append(pts)
                  .append("}").append(b < nb ? "," : "").append("\n");
            }
            sb.append(ind).append("  ]\n");
            sb.append(ind).append("}");
            return sb.toString();
        } catch (Throwable t) {
            return "{\"available\": false, \"geometry_tag\": " + quote(gtag)
                + ", \"error\": " + quote(t.getClass().getSimpleName() + ": " + t.getMessage()) + "}";
        }
    }

    public static void outputError(String errorCode, String message, String details) {
        StringBuilder sb = new StringBuilder();
        sb.append("{\n");
        sb.append("  \"status\": \"ERROR\",\n");
        sb.append("  \"error_code\": ").append(quote(errorCode)).append(",\n");
        sb.append("  \"message\": ").append(quote(message)).append(",\n");
        sb.append("  \"details\": ").append(quote(details != null ? details : "")).append("\n");
        sb.append("}\n");
        emitResult(sb.toString());
    }

    public static void outputError(String errorCode, String message, String details, String preconditionsJson) {
        StringBuilder sb = new StringBuilder();
        sb.append("{\n");
        sb.append("  \"status\": \"ERROR\",\n");
        sb.append("  \"error_code\": ").append(quote(errorCode)).append(",\n");
        sb.append("  \"message\": ").append(quote(message)).append(",\n");
        sb.append("  \"details\": ").append(quote(details != null ? details : "")).append(",\n");
        String pre = (preconditionsJson != null && !preconditionsJson.trim().isEmpty()) ? preconditionsJson : "null";
        sb.append("  \"preconditions\": ").append(pre).append("\n");
        sb.append("}\n");
        emitResult(sb.toString());
    }

    public static String doubleArrayToJson(double[] arr) {
        if (arr == null) return "[]";
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) {
            sb.append(arr[i]);
            if (i < arr.length - 1) sb.append(", ");
        }
        sb.append("]");
        return sb.toString();
    }

    public static void emitResult(String json) {
        System.out.println(JSON_START);
        System.out.println(json);
        System.out.println(JSON_END);
    }

    public static String quote(String s) {
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder("\"");
        char[] chars = s.toCharArray();
        for (int i = 0; i < chars.length; i++) {
            char c = chars[i];
            switch (c) {
                case '\\': sb.append("\\\\"); break;
                case '\"': sb.append("\\\""); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < ' ' || c > 126) {
                        sb.append(String.format("\\u%04x", Integer.valueOf((int) c)));
                    } else {
                        sb.append(c);
                    }
            }
        }
        sb.append("\"");
        return sb.toString();
    }

    public static String stringArrayToJson(String[] arr) {
        if (arr == null) return "[]";
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) {
            sb.append(quote(arr[i]));
            if (i < arr.length - 1) sb.append(", ");
        }
        sb.append("]");
        return sb.toString();
    }

    public static String intArrayToJson(int[] arr) {
        if (arr == null) return "[]";
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < arr.length; i++) {
            sb.append(arr[i]);
            if (i < arr.length - 1) sb.append(", ");
        }
        sb.append("]");
        return sb.toString();
    }

    private static String invokeStringMethod(Object obj, String methodName) {
        if (obj == null) return "";
        try {
            Object res = obj.getClass().getMethod(methodName).invoke(obj);
            return res != null ? res.toString() : "";
        } catch (Exception e) {
            return "";
        }
    }

    public static String getStackTrace(Throwable t) {
        StringWriter sw = new StringWriter();
        t.printStackTrace(new PrintWriter(sw));
        return sw.toString();
    }
}
