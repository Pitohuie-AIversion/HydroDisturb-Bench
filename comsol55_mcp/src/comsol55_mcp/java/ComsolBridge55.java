import com.comsol.model.*;
import com.comsol.model.util.*;
import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.DigestOutputStream;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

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
            } else if ("export-field-binary".equals(command)) {
                if (args.length != 4) {
                    outputError(
                        "INVALID_PARAMETER",
                        "Usage: export-field-binary <modelPath> <outputNpyPath> <base64:exportSpecJson>",
                        ""
                    );
                    return;
                }
                handleExportFieldBinary(args[1], args[2], args[3]);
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

    // -----------------------------------------------------------------------
    // Binary flow-field tensor export (.npy v1.0 per-solnum streaming)
    // -----------------------------------------------------------------------

    private static void handleExportFieldBinary(String modelPath, String outputNpyPath, String exportSpecArg) {
        if (outputNpyPath == null || outputNpyPath.trim().isEmpty()) {
            outputError("INVALID_PARAMETER", "outputNpyPath must be non-empty", "");
            return;
        }
        Map<String, Object> spec;
        try {
            spec = decodeExportSpec(exportSpecArg);
        } catch (Throwable t) {
            outputError("INVALID_PARAMETER", "Invalid exportSpecJson: " + t.getMessage(), getStackTrace(t));
            return;
        }

        String dtype = binAsString(spec.get("dtype"), "float32").toLowerCase(Locale.ROOT);
        if (!"float32".equals(dtype) && !"float64".equals(dtype)) {
            outputError("INVALID_PARAMETER", "Unsupported dtype '" + dtype + "'; expected 'float32' or 'float64'", "");
            return;
        }
        String axisOrder = binAsString(spec.get("axis_order"), "C_Z_Y_X").toUpperCase(Locale.ROOT);
        if (!"C_Z_Y_X".equals(axisOrder) && !"C_X_Y_Z".equals(axisOrder)
                && !"C_Y_X".equals(axisOrder) && !"C_X_Y".equals(axisOrder)) {
            outputError("INVALID_PARAMETER", "Unsupported axis_order '" + axisOrder + "'", "");
            return;
        }
        boolean squeezeT = binAsBoolean(spec.get("squeeze_t"), false);
        String metaJsonPath = binAsString(spec.get("meta_json_path"), "").trim();

        Model model;
        try {
            ModelUtil.clear();
            model = ModelUtil.loadCopy("Model", modelPath);
        } catch (Throwable t) {
            String msg = t.getMessage() != null ? t.getMessage() : "";
            String lower = msg.toLowerCase(Locale.ROOT);
            if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                outputError("MODEL_NOT_FOUND", "Target model file not found: " + modelPath, getStackTrace(t));
            } else {
                outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, getStackTrace(t));
            }
            return;
        }

        String tmpNumTag = null;
        File tmpNpyFile = null;
        File tmpMetaFile = null;
        try {
            String reqDset = binAsString(spec.get("dataset_tag"), "auto").trim();
            String targetDset = null;
            String targetSolTag = "";
            String[] dtags = model.result().dataset().tags();
            if (reqDset.isEmpty() || "auto".equalsIgnoreCase(reqDset)) {
                int maxStepsFound = -1;
                for (int i = 0; i < dtags.length; i++) {
                    try {
                        DatasetFeature d = model.result().dataset(dtags[i]);
                        if ("Solution".equals(d.getType())) {
                            String sol = "";
                            try { sol = d.getString("solution"); } catch (Throwable ignored) {}
                            if (sol != null && !sol.isEmpty() && binContainsTag(model.sol().tags(), sol)) {
                                int steps = 0;
                                try {
                                    double[] pv = model.sol(sol).getPVals();
                                    steps = (pv != null) ? pv.length : 0;
                                } catch (Throwable ignored) {}
                                if (steps > maxStepsFound) {
                                    maxStepsFound = steps;
                                    targetDset = dtags[i];
                                    targetSolTag = sol;
                                }
                            }
                        }
                    } catch (Throwable ignored) {}
                }
            } else {
                if (!binContainsTag(dtags, reqDset)) {
                    outputError("NODE_NOT_FOUND", "Dataset '" + reqDset + "' not found in model", "Available: " + Arrays.toString(dtags));
                    return;
                }
                targetDset = reqDset;
                try {
                    targetSolTag = model.result().dataset(targetDset).getString("solution");
                } catch (Throwable ignored) {}
            }

            if (targetDset == null) {
                outputError("NODE_NOT_FOUND", "No Solution dataset found in model", "Available datasets: " + Arrays.toString(dtags));
                return;
            }

            double[] allPvals = null;
            if (targetSolTag != null && !targetSolTag.isEmpty() && binContainsTag(model.sol().tags(), targetSolTag)) {
                try {
                    allPvals = model.sol(targetSolTag).getPVals();
                } catch (Throwable ignored) {}
            }
            int maxSolCount = (allPvals != null) ? allPvals.length : 0;

            Object rawSolnums = spec.get("solnums");
            boolean solnumsSpecified = false;
            int[] solnums;
            if (rawSolnums == null || (rawSolnums instanceof String
                    && ("auto".equalsIgnoreCase(((String) rawSolnums).trim())
                        || "all".equalsIgnoreCase(((String) rawSolnums).trim())
                        || ((String) rawSolnums).trim().isEmpty()))) {
                int count = (maxSolCount > 0) ? maxSolCount : 1;
                solnums = new int[count];
                for (int i = 0; i < count; i++) {
                    solnums[i] = i + 1;
                }
            } else if (rawSolnums instanceof List) {
                List<?> snList = (List<?>) rawSolnums;
                if (snList.isEmpty()) {
                    outputError("INVALID_PARAMETER", "solnums array must be non-empty", "");
                    return;
                }
                solnums = new int[snList.size()];
                for (int i = 0; i < snList.size(); i++) {
                    int sn = binAsInt(snList.get(i));
                    if (sn < 1 || (maxSolCount > 0 && sn > maxSolCount)) {
                        outputError("INVALID_PARAMETER", "solnum out of range: " + sn + " (max=" + maxSolCount + ")", "");
                        return;
                    }
                    solnums[i] = sn;
                }
                solnumsSpecified = true;
            } else {
                outputError("INVALID_PARAMETER", "solnums must be an array of 1-based integers or 'auto'", "");
                return;
            }

            double[] times = new double[solnums.length];
            for (int ti = 0; ti < solnums.length; ti++) {
                int sn = solnums[ti];
                if (allPvals != null && sn >= 1 && sn <= allPvals.length) {
                    times[ti] = allPvals[sn - 1];
                } else {
                    times[ti] = 0.0;
                }
            }

            Map<String, Object> gridMap = binAsMapOrNull(spec.get("grid"));
            int sdim = inferModelSdim(model, gridMap);
            if (sdim != 2 && sdim != 3) {
                outputError("INVALID_PARAMETER", "Only 2D and 3D grids are supported (got sdim=" + sdim + ")", "");
                return;
            }

            String[] exprs;
            Object rawExprs = spec.get("expressions");
            if (rawExprs instanceof List) {
                List<?> el = (List<?>) rawExprs;
                if (el.isEmpty()) {
                    outputError("INVALID_PARAMETER", "expressions must be non-empty", "");
                    return;
                }
                exprs = new String[el.size()];
                for (int i = 0; i < el.size(); i++) {
                    exprs[i] = el.get(i) != null ? String.valueOf(el.get(i)) : "";
                    if (exprs[i].trim().isEmpty()) {
                        outputError("INVALID_PARAMETER", "Expression at index " + i + " is empty", "");
                        return;
                    }
                }
            } else if (rawExprs == null) {
                exprs = (sdim == 3) ? new String[]{"u", "w", "v", "p"} : new String[]{"u", "v", "p"};
            } else {
                outputError("INVALID_PARAMETER", "expressions must be a JSON array of strings", "");
                return;
            }

            double[] gx;
            double[] gy;
            double[] gz = null;
            if (gridMap == null || gridMap.isEmpty()) {
                if (sdim == 3) {
                    gx = buildUniformAxis(-0.6, 0.01875, 192, true);
                    gy = buildUniformAxis(-2.1, 0.01875, 64, true);
                    gz = buildUniformAxis(-0.9, 0.01875, 96, true);
                } else {
                    outputError("INVALID_PARAMETER", "grid with 'x' and 'y' axes is required for 2D models", "");
                    return;
                }
            } else {
                gx = parseGridAxis(gridMap.get("x"), "x");
                gy = parseGridAxis(gridMap.get("y"), "y");
                if (sdim == 3) {
                    gz = parseGridAxis(gridMap.get("z"), "z");
                }
            }

            int nx = gx.length;
            int ny = gy.length;
            int nz = (sdim == 3) ? gz.length : 1;
            long nPtsLong = (long) nx * (long) ny * (long) nz;
            if (nPtsLong <= 0 || nPtsLong > (long) Integer.MAX_VALUE) {
                outputError("INVALID_PARAMETER", "Grid point count out of bounds: " + nPtsLong, "");
                return;
            }
            int nPts = (int) nPtsLong;

            double[][] coords = new double[sdim][nPts];
            int[] spatialShape;
            if (sdim == 3) {
                if ("C_X_Y_Z".equals(axisOrder) || "C_X_Y".equals(axisOrder)) {
                    spatialShape = new int[]{nx, nz, ny};
                    for (int ix = 0; ix < nx; ix++) {
                        for (int iz = 0; iz < nz; iz++) {
                            for (int iy = 0; iy < ny; iy++) {
                                int p = (ix * nz + iz) * ny + iy;
                                coords[0][p] = gx[ix];
                                coords[1][p] = gy[iy];
                                coords[2][p] = gz[iz];
                            }
                        }
                    }
                } else {
                    spatialShape = new int[]{ny, nz, nx};
                    for (int iy = 0; iy < ny; iy++) {
                        for (int iz = 0; iz < nz; iz++) {
                            for (int ix = 0; ix < nx; ix++) {
                                int p = (iy * nz + iz) * nx + ix;
                                coords[0][p] = gx[ix];
                                coords[1][p] = gy[iy];
                                coords[2][p] = gz[iz];
                            }
                        }
                    }
                }
            } else {
                if ("C_X_Y_Z".equals(axisOrder) || "C_X_Y".equals(axisOrder)) {
                    spatialShape = new int[]{nx, ny};
                    for (int ix = 0; ix < nx; ix++) {
                        for (int iy = 0; iy < ny; iy++) {
                            int p = ix * ny + iy;
                            coords[0][p] = gx[ix];
                            coords[1][p] = gy[iy];
                        }
                    }
                } else {
                    spatialShape = new int[]{ny, nx};
                    for (int iy = 0; iy < ny; iy++) {
                        for (int ix = 0; ix < nx; ix++) {
                            int p = iy * nx + ix;
                            coords[0][p] = gx[ix];
                            coords[1][p] = gy[iy];
                        }
                    }
                }
            }

            boolean[] solidMask = null;
            Map<String, Object> cylMap = binAsMapOrNull(spec.get("solid_cylinder"));
            if (cylMap != null && binAsBoolean(cylMap.get("mask_inside"), true)) {
                double radius = binAsDouble(cylMap.get("radius"), 0.0);
                if (radius > 0.0) {
                    double cx = binAsDouble(cylMap.get("x"), 0.0);
                    double cOther = (sdim == 3)
                        ? (cylMap.containsKey("z_cross") ? binAsDouble(cylMap.get("z_cross"), 0.0) : binAsDouble(cylMap.get("z"), 0.0))
                        : (cylMap.containsKey("y") ? binAsDouble(cylMap.get("y"), 0.0) : binAsDouble(cylMap.get("z_cross"), 0.0));
                    int otherIdx = (sdim == 3) ? 2 : 1;
                    solidMask = new boolean[nPts];
                    for (int p = 0; p < nPts; p++) {
                        double dx = coords[0][p] - cx;
                        double dz = coords[otherIdx][p] - cOther;
                        if (Math.hypot(dx, dz) <= radius) {
                            solidMask[p] = true;
                        }
                    }
                }
            }

            int[] shape;
            if (squeezeT && solnums.length == 1) {
                shape = new int[1 + spatialShape.length];
                shape[0] = exprs.length;
                for (int i = 0; i < spatialShape.length; i++) {
                    shape[1 + i] = spatialShape[i];
                }
            } else {
                shape = new int[2 + spatialShape.length];
                shape[0] = solnums.length;
                shape[1] = exprs.length;
                for (int i = 0; i < spatialShape.length; i++) {
                    shape[2 + i] = spatialShape[i];
                }
            }

            tmpNumTag = model.result().numerical().uniquetag("tmp_bin_interp");
            NumericalFeature nf = model.result().numerical().create(tmpNumTag, "Interp");
            nf.set("data", targetDset);
            try { nf.selection().all(); } catch (Throwable ignored) {}
            nf.set("expr", exprs);
            nf.setInterpolationCoordinates(coords);
            if (nf.hasProperty("coorderr")) {
                try {
                    nf.set("coorderr", false);
                } catch (Throwable ignored) {
                    try { nf.set("coorderr", "off"); } catch (Throwable ignored2) {}
                }
            }
            boolean useSolnum = (maxSolCount > 0) || solnumsSpecified;
            if (useSolnum) {
                if (nf.hasProperty("solrepresentation")) {
                    try { nf.set("solrepresentation", "solnum"); } catch (Throwable ignored) {}
                }
                if (nf.hasProperty("innerinput")) {
                    try { nf.set("innerinput", "manual"); } catch (Throwable ignored) {}
                }
            }

            File outNpyFile = new File(outputNpyPath).getAbsoluteFile();
            File outDir = outNpyFile.getParentFile();
            if (outDir != null && !outDir.isDirectory() && !outDir.mkdirs()) {
                outputError("MODEL_VALIDATION_FAILED", "Failed to create output directory: " + outDir, "");
                return;
            }
            tmpNpyFile = new File(outDir, ".tmp_" + outNpyFile.getName() + "." + UUID.randomUUID().toString().replace("-", ""));

            boolean isFloat64 = "float64".equals(dtype);
            String descr = isFloat64 ? "<f8" : "<f4";
            byte[] npyHeader = buildNpyV1Header(descr, shape);

            MessageDigest md = MessageDigest.getInstance("SHA-256");
            long bytesWritten = 0L;
            long nonFiniteCount = 0L;
            String[] units = new String[exprs.length];
            for (int i = 0; i < units.length; i++) {
                units[i] = "";
            }

            BufferedOutputStream bos = null;
            try {
                DigestOutputStream dos = new DigestOutputStream(new FileOutputStream(tmpNpyFile), md);
                bos = new BufferedOutputStream(dos, 65536);
                bos.write(npyHeader);
                bytesWritten += npyHeader.length;

                ByteBuffer buf = ByteBuffer.allocate(65536).order(ByteOrder.LITTLE_ENDIAN);
                for (int ti = 0; ti < solnums.length; ti++) {
                    if (useSolnum && nf.hasProperty("solnum")) {
                        nf.set("solnum", new int[]{solnums[ti]});
                    }
                    double[][] frame = evaluateInterpFrame(nf, exprs.length, nPts);
                    if (ti == 0) {
                        try {
                            if (nf.hasProperty("unit")) {
                                String[] uArr = nf.getStringArray("unit");
                                if (uArr != null) {
                                    for (int u = 0; u < Math.min(uArr.length, units.length); u++) {
                                        units[u] = uArr[u] != null ? uArr[u] : "";
                                    }
                                }
                            }
                        } catch (Throwable ignored) {}
                    }

                    for (int e = 0; e < exprs.length; e++) {
                        double[] chan = frame[e];
                        for (int p = 0; p < nPts; p++) {
                            double val;
                            if (solidMask != null && solidMask[p]) {
                                val = 0.0;
                            } else {
                                val = chan[p];
                                if (!binIsFinite(val)) {
                                    nonFiniteCount++;
                                }
                            }
                            if (isFloat64) {
                                if (buf.remaining() < 8) {
                                    bos.write(buf.array(), 0, buf.position());
                                    bytesWritten += buf.position();
                                    buf.clear();
                                }
                                buf.putDouble(val);
                            } else {
                                if (buf.remaining() < 4) {
                                    bos.write(buf.array(), 0, buf.position());
                                    bytesWritten += buf.position();
                                    buf.clear();
                                }
                                buf.putFloat((float) val);
                            }
                        }
                    }
                }
                if (buf.position() > 0) {
                    bos.write(buf.array(), 0, buf.position());
                    bytesWritten += buf.position();
                    buf.clear();
                }
                bos.flush();
            } finally {
                if (bos != null) {
                    try { bos.close(); } catch (Throwable ignored) {}
                }
            }

            try {
                Files.move(tmpNpyFile.toPath(), outNpyFile.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            } catch (Throwable atomicErr) {
                Files.move(tmpNpyFile.toPath(), outNpyFile.toPath(), StandardCopyOption.REPLACE_EXISTING);
            }
            tmpNpyFile = null;

            String sha256 = binBytesToHex(md.digest());

            Map<String, Object> summary = new LinkedHashMap<String, Object>();
            summary.put("status", "SUCCESS");
            summary.put("operation", "export_field_binary");
            summary.put("model_path", modelPath);
            summary.put("comsol_version", ModelUtil.getComsolVersion());
            summary.put("dataset_tag", targetDset);
            summary.put("solution_tag", targetSolTag);
            summary.put("sdim", Integer.valueOf(sdim));
            summary.put("axis_order", axisOrder);
            summary.put("expressions", Arrays.asList(exprs));
            summary.put("units", Arrays.asList(units));
            summary.put("solnums", solnums);
            summary.put("times", times);
            summary.put("output_npy", outNpyFile.getAbsolutePath());
            summary.put("shape", shape);
            summary.put("dtype", dtype);
            summary.put("bytes_written", Long.valueOf(bytesWritten));
            summary.put("non_finite_count", Long.valueOf(nonFiniteCount));
            summary.put("sha256", sha256);

            String resolvedMetaPath = null;
            if (!metaJsonPath.isEmpty()) {
                File metaFile = new File(metaJsonPath).getAbsoluteFile();
                File metaDir = metaFile.getParentFile();
                if (metaDir != null && !metaDir.isDirectory() && !metaDir.mkdirs()) {
                    outputError("MODEL_VALIDATION_FAILED", "Failed to create meta directory: " + metaDir, "");
                    return;
                }
                resolvedMetaPath = metaFile.getAbsolutePath();
                summary.put("meta_json_path", resolvedMetaPath);
                tmpMetaFile = new File(metaDir, ".tmp_" + metaFile.getName() + "." + UUID.randomUUID().toString().replace("-", ""));
                byte[] metaBytes = binToJson(summary).getBytes(StandardCharsets.UTF_8);
                FileOutputStream mfos = null;
                try {
                    mfos = new FileOutputStream(tmpMetaFile);
                    mfos.write(metaBytes);
                    mfos.flush();
                } finally {
                    if (mfos != null) {
                        try { mfos.close(); } catch (Throwable ignored) {}
                    }
                }
                try {
                    Files.move(tmpMetaFile.toPath(), metaFile.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
                } catch (Throwable atomicErr) {
                    Files.move(tmpMetaFile.toPath(), metaFile.toPath(), StandardCopyOption.REPLACE_EXISTING);
                }
                tmpMetaFile = null;
            } else {
                summary.put("meta_json_path", null);
            }

            emitResult(binToJson(summary));
        } catch (IllegalArgumentException e) {
            outputError("INVALID_PARAMETER", "export-field-binary invalid parameter: " + e.getMessage(), getStackTrace(e));
        } catch (Throwable t) {
            outputError("SOLVER_FAILED", "export-field-binary failed: " + t.getMessage(), getStackTrace(t));
        } finally {
            if (tmpNpyFile != null && tmpNpyFile.exists()) {
                try { tmpNpyFile.delete(); } catch (Throwable ignored) {}
            }
            if (tmpMetaFile != null && tmpMetaFile.exists()) {
                try { tmpMetaFile.delete(); } catch (Throwable ignored) {}
            }
            if (tmpNumTag != null) {
                try { model.result().numerical().remove(tmpNumTag); } catch (Throwable ignored) {}
            }
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    private static double[][] evaluateInterpFrame(NumericalFeature nf, int nExpr, int nPts) {
        double[][][] d3 = null;
        try {
            d3 = nf.getData();
        } catch (Throwable ignored) {}
        if (d3 != null && d3.length == nExpr) {
            boolean ok = true;
            double[][] out = new double[nExpr][];
            for (int e = 0; e < nExpr; e++) {
                if (d3[e] == null) {
                    ok = false;
                    break;
                }
                if (d3[e].length != 1) {
                    throw new IllegalStateException(
                        "Expected single solnum slice per expression from getData(), got "
                        + d3[e].length + " at expression index " + e);
                }
                if (d3[e][0] == null || d3[e][0].length != nPts) {
                    ok = false;
                    break;
                }
                out[e] = d3[e][0];
            }
            if (ok) {
                return out;
            }
        }

        double[][] d2 = null;
        try {
            d2 = nf.getReal();
        } catch (Throwable ignored) {}
        if (d2 != null && d2.length > 0) {
            if (d2.length == nExpr && d2[0] != null && d2[0].length == nPts) {
                boolean ok = true;
                for (int e = 0; e < nExpr; e++) {
                    if (d2[e] == null || d2[e].length != nPts) {
                        ok = false;
                        break;
                    }
                }
                if (ok) {
                    return d2;
                }
            }
            if (d2.length == nPts && d2[0] != null && d2[0].length == nExpr) {
                double[][] out = new double[nExpr][nPts];
                for (int p = 0; p < nPts; p++) {
                    for (int e = 0; e < nExpr; e++) {
                        out[e][p] = d2[p][e];
                    }
                }
                return out;
            }
            if (nExpr == 1 && d2.length == 1 && d2[0] != null && d2[0].length == nPts) {
                return d2;
            }
        }

        int nd = -1;
        try { nd = nf.getNData(); } catch (Throwable ignored) {}
        throw new IllegalStateException(
            "Interp returned unexpected data dimensions (expected nExpr=" + nExpr + ", nPts=" + nPts
            + ", getNData=" + nd
            + ", getData.len=" + (d3 != null ? d3.length : -1)
            + ", getReal.len=" + (d2 != null ? d2.length : -1) + ")"
        );
    }

    private static byte[] buildNpyV1Header(String descr, int[] shape) {
        StringBuilder shapeStr = new StringBuilder("(");
        for (int i = 0; i < shape.length; i++) {
            if (i > 0) shapeStr.append(", ");
            shapeStr.append(shape[i]);
        }
        shapeStr.append(",)");
        String dict = "{'descr': '" + descr + "', 'fortran_order': False, 'shape': " + shapeStr.toString() + ", }";
        int preamble = 10;
        int rawLen = dict.length() + 1;
        int pad = (64 - ((preamble + rawLen) % 64)) % 64;
        int headerLen = rawLen + pad;
        if (headerLen > 65535) {
            throw new IllegalStateException("NumPy v1.0 header exceeds 65535 bytes: " + headerLen);
        }
        byte[] out = new byte[preamble + headerLen];
        out[0] = (byte) 0x93;
        out[1] = 'N';
        out[2] = 'U';
        out[3] = 'M';
        out[4] = 'P';
        out[5] = 'Y';
        out[6] = 1;
        out[7] = 0;
        out[8] = (byte) (headerLen & 0xFF);
        out[9] = (byte) ((headerLen >> 8) & 0xFF);
        byte[] dictBytes = dict.getBytes(StandardCharsets.US_ASCII);
        System.arraycopy(dictBytes, 0, out, 10, dictBytes.length);
        for (int i = 0; i < pad; i++) {
            out[10 + dictBytes.length + i] = (byte) ' ';
        }
        out[out.length - 1] = (byte) '\n';
        return out;
    }

    private static int inferModelSdim(Model model, Map<String, Object> gridMap) {
        if (gridMap != null && !gridMap.isEmpty()) {
            if (gridMap.containsKey("z") && gridMap.get("z") != null) {
                return 3;
            }
            if (gridMap.containsKey("x") && gridMap.containsKey("y")) {
                return 2;
            }
        }
        try {
            String[] ctags = model.component().tags();
            for (int i = 0; i < ctags.length; i++) {
                ModelNode comp = model.component(ctags[i]);
                String[] gtags = comp.geom().tags();
                if (gtags.length > 0) {
                    return comp.geom(gtags[0]).getSDim();
                }
            }
        } catch (Throwable ignored) {}
        return 3;
    }

    private static double[] buildUniformAxis(double minVal, double step, int count, boolean cellCentered) {
        if (count < 1) {
            throw new IllegalArgumentException("Axis count must be >= 1");
        }
        double[] arr = new double[count];
        double offset = cellCentered ? 0.5 : 0.0;
        for (int i = 0; i < count; i++) {
            arr[i] = minVal + (i + offset) * step;
        }
        return arr;
    }

    private static double[] parseGridAxis(Object axisObj, String axisName) {
        if (axisObj instanceof List) {
            List<?> vals = (List<?>) axisObj;
            if (vals.isEmpty()) {
                throw new IllegalArgumentException("Grid axis '" + axisName + "' values list is empty");
            }
            double[] arr = new double[vals.size()];
            for (int i = 0; i < vals.size(); i++) {
                arr[i] = binAsDouble(vals.get(i), Double.NaN);
                if (!binIsFinite(arr[i])) {
                    throw new IllegalArgumentException("Non-finite coordinate in axis '" + axisName + "'");
                }
            }
            return arr;
        }
        Map<String, Object> axisMap = binAsMapOrNull(axisObj);
        if (axisMap == null) {
            throw new IllegalArgumentException("Missing or invalid grid axis '" + axisName + "'");
        }
        if (axisMap.get("values") instanceof List) {
            return parseGridAxis(axisMap.get("values"), axisName);
        }
        int count = binAsInt(axisMap.get("count"));
        if (count < 1) {
            throw new IllegalArgumentException("Grid axis '" + axisName + "' count must be >= 1");
        }
        double minVal = binAsDouble(axisMap.get("min"), Double.NaN);
        if (!binIsFinite(minVal)) {
            throw new IllegalArgumentException("Grid axis '" + axisName + "' requires finite 'min'");
        }
        if (axisMap.containsKey("step") && axisMap.get("step") != null) {
            double step = binAsDouble(axisMap.get("step"), Double.NaN);
            if (!binIsFinite(step) || step == 0.0) {
                throw new IllegalArgumentException("Grid axis '" + axisName + "' requires non-zero finite 'step'");
            }
            boolean cellCentered = binAsBoolean(axisMap.get("cell_centered"), true);
            double offset = axisMap.containsKey("offset") && axisMap.get("offset") != null
                ? binAsDouble(axisMap.get("offset"), cellCentered ? 0.5 : 0.0)
                : (cellCentered ? 0.5 : 0.0);
            double[] arr = new double[count];
            for (int i = 0; i < count; i++) {
                arr[i] = minVal + (i + offset) * step;
            }
            return arr;
        }
        if (axisMap.containsKey("max") && axisMap.get("max") != null) {
            double maxVal = binAsDouble(axisMap.get("max"), Double.NaN);
            if (!binIsFinite(maxVal)) {
                throw new IllegalArgumentException("Grid axis '" + axisName + "' requires finite 'max'");
            }
            boolean cellCentered = binAsBoolean(axisMap.get("cell_centered"), false);
            double[] arr = new double[count];
            if (cellCentered) {
                double step = (maxVal - minVal) / count;
                for (int i = 0; i < count; i++) {
                    arr[i] = minVal + (i + 0.5) * step;
                }
            } else if (count == 1) {
                arr[0] = minVal;
            } else {
                for (int i = 0; i < count; i++) {
                    arr[i] = minVal + (maxVal - minVal) * i / (count - 1);
                }
                arr[0] = minVal;
                arr[count - 1] = maxVal;
            }
            return arr;
        }
        throw new IllegalArgumentException("Grid axis '" + axisName + "' requires 'step' or 'max' or 'values'");
    }

    private static boolean binContainsTag(String[] tags, String tag) {
        if (tags == null || tag == null) return false;
        for (int i = 0; i < tags.length; i++) {
            if (tag.equals(tags[i])) return true;
        }
        return false;
    }

    private static boolean binIsFinite(double d) {
        return !Double.isNaN(d) && !Double.isInfinite(d);
    }

    private static String binBytesToHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (int i = 0; i < bytes.length; i++) {
            sb.append(String.format(Locale.ROOT, "%02x", Integer.valueOf(bytes[i] & 0xFF)));
        }
        return sb.toString();
    }

    private static String binAsString(Object o, String def) {
        if (o == null) return def;
        String s = String.valueOf(o);
        return s.isEmpty() ? def : s;
    }

    private static boolean binAsBoolean(Object o, boolean def) {
        if (o instanceof Boolean) return ((Boolean) o).booleanValue();
        if (o instanceof String) return Boolean.parseBoolean(((String) o).trim());
        return def;
    }

    private static int binAsInt(Object o) {
        if (o instanceof Number) return ((Number) o).intValue();
        if (o instanceof String) return Integer.parseInt(((String) o).trim());
        throw new IllegalArgumentException("Expected integer value, got: " + o);
    }

    private static double binAsDouble(Object o, double def) {
        if (o == null) return def;
        if (o instanceof Number) return ((Number) o).doubleValue();
        if (o instanceof String) return Double.parseDouble(((String) o).trim());
        return def;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> binAsMapOrNull(Object o) {
        if (o instanceof Map) return (Map<String, Object>) o;
        return null;
    }

    private static String binToJson(Object value) {
        if (value == null) return "null";
        if (value instanceof String) return quote((String) value);
        if (value instanceof Boolean) return ((Boolean) value).booleanValue() ? "true" : "false";
        if (value instanceof Number) {
            double d = ((Number) value).doubleValue();
            if (!binIsFinite(d)) return "null";
            if (value instanceof Long || value instanceof Integer) return value.toString();
            return Double.toString(d);
        }
        if (value instanceof Map) {
            StringBuilder sb = new StringBuilder("{");
            boolean first = true;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                if (!first) sb.append(",");
                sb.append(quote(String.valueOf(entry.getKey()))).append(":").append(binToJson(entry.getValue()));
                first = false;
            }
            return sb.append("}").toString();
        }
        if (value instanceof Iterable) {
            StringBuilder sb = new StringBuilder("[");
            boolean first = true;
            for (Object item : (Iterable<?>) value) {
                if (!first) sb.append(",");
                sb.append(binToJson(item));
                first = false;
            }
            return sb.append("]").toString();
        }
        if (value.getClass().isArray()) {
            StringBuilder sb = new StringBuilder("[");
            int len = java.lang.reflect.Array.getLength(value);
            for (int i = 0; i < len; i++) {
                if (i > 0) sb.append(",");
                sb.append(binToJson(java.lang.reflect.Array.get(value, i)));
            }
            return sb.append("]").toString();
        }
        return quote(value.toString());
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> decodeExportSpec(String arg) throws Exception {
        if (arg == null || arg.trim().isEmpty()) {
            throw new IllegalArgumentException("Missing exportSpecJson argument");
        }
        String raw;
        String trimmed = arg.trim();
        if (trimmed.startsWith("{")) {
            raw = trimmed;
        } else {
            String b64 = trimmed.startsWith("base64:") ? trimmed.substring(7) : trimmed;
            byte[] decoded = Base64.getDecoder().decode(b64);
            raw = new String(decoded, StandardCharsets.UTF_8);
        }
        Object parsed = BinJsonParser.parse(raw);
        if (!(parsed instanceof Map)) {
            throw new IllegalArgumentException("exportSpecJson must decode to a JSON object");
        }
        return (Map<String, Object>) parsed;
    }

    static final class BinJsonParser {
        private final String src;
        private int pos;

        BinJsonParser(String src) {
            this.src = src;
            this.pos = 0;
        }

        static Object parse(String text) {
            if (text == null) {
                throw new IllegalArgumentException("JSON payload is null");
            }
            BinJsonParser parser = new BinJsonParser(text);
            Object val = parser.readValue();
            parser.skipWhitespace();
            if (parser.pos != parser.src.length()) {
                throw new IllegalArgumentException("Trailing characters at JSON position " + parser.pos);
            }
            return val;
        }

        private void skipWhitespace() {
            while (pos < src.length()) {
                char ch = src.charAt(pos);
                if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n') {
                    pos++;
                } else {
                    break;
                }
            }
        }

        private char peek() {
            skipWhitespace();
            if (pos >= src.length()) {
                throw new IllegalArgumentException("Unexpected end of JSON input");
            }
            return src.charAt(pos);
        }

        private Object readValue() {
            char ch = peek();
            if (ch == '{') return readObject();
            if (ch == '[') return readArray();
            if (ch == '"') return readString();
            if (ch == 't') return readLiteral("true", Boolean.TRUE);
            if (ch == 'f') return readLiteral("false", Boolean.FALSE);
            if (ch == 'n') return readLiteral("null", null);
            if (ch == '-' || (ch >= '0' && ch <= '9')) return readNumber();
            throw new IllegalArgumentException("Unexpected JSON char '" + ch + "' at position " + pos);
        }

        private Map<String, Object> readObject() {
            pos++;
            Map<String, Object> map = new LinkedHashMap<String, Object>();
            if (peek() == '}') {
                pos++;
                return map;
            }
            while (true) {
                if (peek() != '"') {
                    throw new IllegalArgumentException("Expected string key at position " + pos);
                }
                String key = readString();
                if (peek() != ':') {
                    throw new IllegalArgumentException("Expected ':' after key at position " + pos);
                }
                pos++;
                Object val = readValue();
                map.put(key, val);
                char next = peek();
                if (next == ',') {
                    pos++;
                } else if (next == '}') {
                    pos++;
                    return map;
                } else {
                    throw new IllegalArgumentException("Expected ',' or '}' at position " + pos);
                }
            }
        }

        private List<Object> readArray() {
            pos++;
            List<Object> list = new ArrayList<Object>();
            if (peek() == ']') {
                pos++;
                return list;
            }
            while (true) {
                list.add(readValue());
                char next = peek();
                if (next == ',') {
                    pos++;
                } else if (next == ']') {
                    pos++;
                    return list;
                } else {
                    throw new IllegalArgumentException("Expected ',' or ']' at position " + pos);
                }
            }
        }

        private String readString() {
            pos++;
            StringBuilder sb = new StringBuilder();
            while (pos < src.length()) {
                char ch = src.charAt(pos++);
                if (ch == '"') {
                    return sb.toString();
                }
                if (ch == '\\') {
                    if (pos >= src.length()) {
                        throw new IllegalArgumentException("Unterminated string escape");
                    }
                    char esc = src.charAt(pos++);
                    switch (esc) {
                        case '"': sb.append('"'); break;
                        case '\\': sb.append('\\'); break;
                        case '/': sb.append('/'); break;
                        case 'b': sb.append('\b'); break;
                        case 'f': sb.append('\f'); break;
                        case 'n': sb.append('\n'); break;
                        case 'r': sb.append('\r'); break;
                        case 't': sb.append('\t'); break;
                        case 'u':
                            if (pos + 4 > src.length()) {
                                throw new IllegalArgumentException("Invalid unicode escape");
                            }
                            String hex = src.substring(pos, pos + 4);
                            pos += 4;
                            sb.append((char) Integer.parseInt(hex, 16));
                            break;
                        default:
                            throw new IllegalArgumentException("Invalid escape char: \\" + esc);
                    }
                } else {
                    sb.append(ch);
                }
            }
            throw new IllegalArgumentException("Unterminated JSON string");
        }

        private Object readLiteral(String literal, Object value) {
            if (src.startsWith(literal, pos)) {
                pos += literal.length();
                return value;
            }
            throw new IllegalArgumentException("Invalid JSON literal at position " + pos);
        }

        private Number readNumber() {
            int start = pos;
            if (src.charAt(pos) == '-') pos++;
            if (pos >= src.length() || !Character.isDigit(src.charAt(pos))) {
                throw new IllegalArgumentException("Invalid JSON number at position " + start);
            }
            while (pos < src.length() && Character.isDigit(src.charAt(pos))) pos++;
            boolean isFloat = false;
            if (pos < src.length() && src.charAt(pos) == '.') {
                isFloat = true;
                pos++;
                if (pos >= src.length() || !Character.isDigit(src.charAt(pos))) {
                    throw new IllegalArgumentException("Invalid fraction in JSON number at position " + start);
                }
                while (pos < src.length() && Character.isDigit(src.charAt(pos))) pos++;
            }
            if (pos < src.length() && (src.charAt(pos) == 'e' || src.charAt(pos) == 'E')) {
                isFloat = true;
                pos++;
                if (pos < src.length() && (src.charAt(pos) == '+' || src.charAt(pos) == '-')) pos++;
                if (pos >= src.length() || !Character.isDigit(src.charAt(pos))) {
                    throw new IllegalArgumentException("Invalid exponent in JSON number at position " + start);
                }
                while (pos < src.length() && Character.isDigit(src.charAt(pos))) pos++;
            }
            String token = src.substring(start, pos);
            if (!isFloat) {
                try {
                    return Long.valueOf(Long.parseLong(token));
                } catch (NumberFormatException ignored) {
                    return Double.valueOf(Double.parseDouble(token));
                }
            }
            return Double.valueOf(Double.parseDouble(token));
        }
    }
}
