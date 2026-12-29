import com.comsol.model.*;
import com.comsol.model.physics.*;
import com.comsol.model.util.*;
import java.io.File;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.Charset;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.*;
import java.util.function.Predicate;

/**
 * Universal COMSOL 6.0 Workflow & Catalog Bridge (OpenJDK 11).
 *
 * Uses explicit static named nested classes only (zero lambdas or anonymous inner classes)
 * so compiled bytecode names remain 100% deterministic across javac and comsolcompile.
 * All com.comsol.model.applapi.* and com.comsol.util.license.* references stay strictly
 * isolated inside CatalogDiscovery, InterfaceInspector, AllApplModesPredicate, and
 * AllCouplingsPredicate so comsolbatch workflows never eagerly link applapi classes.
 *
 * COMSOL 6.0 API Adaptations:
 * - Supports Model.{title,description,excludeComputedDataInMph}, getEntityFromModelPath,
 *   thermodynamics(), externalInterface(), TableFeature.addRows, ReportFeature templates,
 *   View.clip, FunctionFeature.importData(String), Selection.entities(), MaterialModel.set,
 *   MultiphysicsCouplingID metadata, ApplModeID.isPDE(), and Pair.elementwise.
 * - Uses hasTag(list.tags(), tag) instead of absent ModelEntityList.hasTag(String).
 * - Infers ApplModeID visibility flags from getDescr(), adapts GeomMeasureFinal, and
 *   adapts export-to-java UTF-8/default-charset decoding.
 * - Rejects 6.4-only envmap, colorTable, configuration, MeshSequence.lockMesh,
 *   nested MultiphysicsCoupling.feature, Ode.field, GeomExport.setType, and 8 Pair contact props
 *   with explicit API_UNSUPPORTED errors.
 */
public final class UniversalWorkflowBridge60 {

    private UniversalWorkflowBridge60() {}

    // -----------------------------------------------------------------------
    // Named static nested classes (zero lambdas / zero anonymous inner classes)
    // -----------------------------------------------------------------------

    static final class AllApplModesPredicate implements Predicate<com.comsol.model.applapi.ApplModeID> {
        @Override
        public boolean test(com.comsol.model.applapi.ApplModeID item) {
            return item != null;
        }
    }

    static final class AllCouplingsPredicate implements Predicate<com.comsol.model.applapi.MultiphysicsCouplingID> {
        @Override
        public boolean test(com.comsol.model.applapi.MultiphysicsCouplingID item) {
            return item != null;
        }
    }

    static final class WorkflowFailure extends RuntimeException {
        final String errorCode;
        final String stage;
        final int stepIndex;
        final String action;
        final String tag;
        final String preconditionsJson;

        WorkflowFailure(String errorCode, String stage, int stepIndex, String action, String tag, String message, Throwable cause) {
            this(errorCode, stage, stepIndex, action, tag, message, cause, null);
        }

        WorkflowFailure(String errorCode, String stage, int stepIndex, String action, String tag, String message, Throwable cause, String preconditionsJson) {
            super(message, cause);
            this.errorCode = errorCode;
            this.stage = stage;
            this.stepIndex = stepIndex;
            this.action = action;
            this.tag = tag;
            this.preconditionsJson = preconditionsJson;
        }
    }

    /** Isolated helper class so comsolbatch workflows do not eagerly link applapi classes. */
    static final class CatalogDiscovery {
        static Map<String, Object> discover(boolean includeHidden, boolean includeDeprecated, boolean checkLicenses) {
            String comsolVersion = ModelUtil.getComsolVersion();

            List<String> licensedProducts = new ArrayList<>();
            List<String> unlicensedProducts = new ArrayList<>();
            Map<String, Boolean> productCache = new LinkedHashMap<>();

            for (com.comsol.util.license.LicenseType lt : com.comsol.util.license.LicenseType.values()) {
                String pname = lt.name();
                boolean has = false;
                if (checkLicenses) {
                    try {
                        has = ModelUtil.hasProduct(new String[]{pname});
                    } catch (Throwable ignored) {
                        has = false;
                    }
                }
                productCache.put(pname, has);
                if (has) {
                    licensedProducts.add(pname);
                } else {
                    unlicensedProducts.add(pname);
                }
            }

            com.comsol.model.applapi.ApplModeID[] allModes =
                com.comsol.model.applapi.ApplModeCreatorManager.getAllIDs(new AllApplModesPredicate());
            List<Map<String, Object>> physicsList = new ArrayList<>();
            if (allModes != null) {
                for (com.comsol.model.applapi.ApplModeID mode : allModes) {
                    String descrLower = safeStr(mode.getDescr()).toLowerCase(Locale.ROOT);
                    boolean isDeprecated = descrLower.contains("deprecated");
                    if (!includeDeprecated && isDeprecated) {
                        continue;
                    }
                    physicsList.add(buildPhysicsItem(mode, checkLicenses, productCache));
                }
            }

            com.comsol.model.applapi.MultiphysicsCouplingID[] allCouplings =
                com.comsol.model.applapi.ApplModeCreatorManager.getAllCouplingIDs(new AllCouplingsPredicate());
            List<Map<String, Object>> couplingList = new ArrayList<>();
            if (allCouplings != null) {
                for (com.comsol.model.applapi.MultiphysicsCouplingID c : allCouplings) {
                    boolean isPubliclyHidden = c.isPubliclyHidden();
                    boolean isHiddenInWizard = c.isHiddenInModelWizard();
                    boolean isDeprecated = c.isDeprecated();
                    boolean isReplaced = c.isReplaced();
                    boolean isDevelop = c.isDevelop();
                    if (!includeHidden && (isPubliclyHidden || isHiddenInWizard || isDevelop)) {
                        continue;
                    }
                    if (!includeDeprecated && (isDeprecated || isReplaced)) {
                        continue;
                    }
                    couplingList.add(buildCouplingItem(c, checkLicenses, productCache));
                }
            }

            Map<String, Object> counts = new LinkedHashMap<>();
            counts.put("licensed_products", licensedProducts.size());
            counts.put("unlicensed_products", unlicensedProducts.size());
            counts.put("physics_interfaces", physicsList.size());
            counts.put("multiphysics_couplings", couplingList.size());

            Map<String, Object> out = new LinkedHashMap<>();
            out.put("status", "SUCCESS");
            out.put("operation", "discover_catalog");
            out.put("comsol_version", safeStr(comsolVersion));
            out.put("licensed_products", licensedProducts);
            out.put("unlicensed_products", unlicensedProducts);
            out.put("physics_interfaces", physicsList);
            out.put("multiphysics_couplings", couplingList);
            out.put("counts", counts);
            return out;
        }

        static Map<String, Object> buildPhysicsItem(
            com.comsol.model.applapi.ApplModeID mode,
            boolean checkLicenses,
            Map<String, Boolean> productCache
        ) {
            // COMSOL 6.0 ApplModeID exposes isPDE() and isSingleton(); visibility flags remain absent
            String reference = "";
            try { reference = safeStr(mode.getReference()); } catch (Throwable ignored) {}
            String descrLower = safeStr(mode.getDescr()).toLowerCase(Locale.ROOT);
            boolean isPubliclyHidden = false;
            boolean isHiddenInWizard = false;
            boolean isHidden = false;
            boolean isDeprecated = descrLower.contains("deprecated");
            boolean isReplaced = false;
            boolean isDevelop = false;
            boolean isSingleton = mode.isSingleton();
            boolean isPde = false;
            try { isPde = mode.isPDE(); } catch (Throwable ignored) {}
            String[] containing = null;
            try { containing = mode.getContainingPhysicsIDs(); } catch (Throwable ignored) {}
            List<String> containingList = containing != null ? Arrays.asList(containing) : Collections.<String>emptyList();

            List<String> sdims = new ArrayList<>();
            List<String> licensedSdims = new ArrayList<>();
            Map<String, List<List<String>>> licenseRequirements = new LinkedHashMap<>();
            Set<String> missingSet = new LinkedHashSet<>();

            com.comsol.model.applapi.SDimType[] sdimArr = mode.getSupportedSDim();
            boolean licensed = false;
            if (sdimArr != null && sdimArr.length > 0) {
                for (com.comsol.model.applapi.SDimType sd : sdimArr) {
                    if (sd == null) continue;
                    String sdName = sd.name();
                    sdims.add(sdName);
                    com.comsol.util.license.LicenseType[][] reqs = null;
                    try {
                        reqs = mode.getLicenseRequirements(sd);
                    } catch (Throwable ignored) {}
                    licenseRequirements.put(sdName, reqsToLists(reqs));
                    if (!checkLicenses || isRequirementsSatisfied(reqs, productCache)) {
                        licensedSdims.add(sdName);
                    } else {
                        collectMissingLicenses(reqs, productCache, missingSet);
                    }
                }
                licensed = !licensedSdims.isEmpty();
            } else {
                com.comsol.util.license.LicenseType[][] reqs = null;
                try {
                    reqs = mode.getLicenseRequirements(null);
                } catch (Throwable ignored) {}
                licenseRequirements.put("ALL", reqsToLists(reqs));
                licensed = !checkLicenses || isRequirementsSatisfied(reqs, productCache);
                if (!licensed) {
                    collectMissingLicenses(reqs, productCache, missingSet);
                }
            }
            List<String> missingLicenses = licensed ? Collections.<String>emptyList() : new ArrayList<>(missingSet);
            boolean sdimUnrestricted = sdims.isEmpty();
            String visStatus = computeVisibilityStatus(isHidden, isDeprecated, isReplaced, isDevelop);
            List<String> ctxReqs = computeContextRequirements(sdims, isSingleton, containingList, Collections.<String>emptyList(), "");

            Map<String, Object> pre = buildPreconditionsPayload(
                safeStr(mode.getID()), "physics", visStatus,
                isHidden, isHiddenInWizard, isPubliclyHidden, isDevelop, isDeprecated, isReplaced,
                "", licensed, licenseRequirements, missingLicenses, sdims, licensedSdims,
                sdimUnrestricted, Collections.<String>emptyList(), Collections.<String>emptyList(),
                ctxReqs, Collections.<Integer>emptyList(), licensed,
                buildInformationalWarnings(isHidden, isDevelop, isDeprecated, isReplaced, isPde, reference),
                buildCatalogBlockingReasons(licensed, missingLicenses, licenseRequirements)
            );

            Map<String, Object> item = new LinkedHashMap<>();
            item.put("id", safeStr(mode.getID()));
            item.put("descr", safeStr(mode.getDescr()));
            item.put("default_tag", safeStr(mode.getDefaultIdentifier()));
            item.put("plugin", safeStr(mode.getPluginName()));
            item.put("sdims", sdims);
            item.put("sdim_unrestricted", sdimUnrestricted);
            item.put("licensed_sdims", licensedSdims);
            item.put("license_requirements", licenseRequirements);
            item.put("missing_licenses", missingLicenses);
            item.put("licensed", licensed);
            item.put("is_pde", isPde);
            item.put("is_hidden", isHidden);
            item.put("is_publicly_hidden", isPubliclyHidden);
            item.put("is_hidden_in_wizard", isHiddenInWizard);
            item.put("is_deprecated", isDeprecated);
            item.put("is_replaced", isReplaced);
            item.put("is_develop", isDevelop);
            item.put("is_singleton", isSingleton);
            item.put("reference", reference);
            item.put("containing_physics_ids", containingList);
            item.put("required_physics_descriptions", Collections.<String>emptyList());
            item.put("allowed_edims", Collections.<Integer>emptyList());
            item.put("hide_reason", "");
            item.put("visibility_status", visStatus);
            item.put("context_requirements", ctxReqs);
            item.put("preconditions", pre);
            return item;
        }

        static Map<String, Object> buildCouplingItem(
            com.comsol.model.applapi.MultiphysicsCouplingID c,
            boolean checkLicenses,
            Map<String, Boolean> productCache
        ) {
            boolean isPubliclyHidden = c.isPubliclyHidden();
            boolean isHiddenInWizard = c.isHiddenInModelWizard();
            boolean isHidden = isPubliclyHidden || isHiddenInWizard;
            boolean isDeprecated = c.isDeprecated();
            boolean isReplaced = c.isReplaced();
            boolean isDevelop = c.isDevelop();
            String reference = "";
            try { reference = safeStr(c.getReference()); } catch (Throwable ignored) {}
            String hideReason = "";
            try { hideReason = safeStr(c.getHideReason()); } catch (Throwable ignored) {}

            String[] reqTypes = null;
            try { reqTypes = c.requiredCouplingTypes(); } catch (Throwable ignored) {}
            List<String> reqPhysics = reqTypes != null ? Arrays.asList(reqTypes) : Collections.<String>emptyList();
            List<?> optTypes = null;
            try { optTypes = c.optionalCouplingTypes(); } catch (Throwable ignored) {}
            List<Object> optPhysics = optTypes != null ? new ArrayList<>(optTypes) : Collections.<Object>emptyList();
            String[] reqDescrs = null;
            try { reqDescrs = c.requiredCouplingTypesDescriptions(); } catch (Throwable ignored) {}
            List<String> reqPhysicsDescr = reqDescrs != null ? Arrays.asList(reqDescrs) : Collections.<String>emptyList();

            List<String> sdims = new ArrayList<>();
            List<String> licensedSdims = new ArrayList<>();
            Map<String, List<List<String>>> licenseRequirements = new LinkedHashMap<>();
            Set<String> missingSet = new LinkedHashSet<>();
            Set<Integer> edimSet = new TreeSet<>();

            com.comsol.model.applapi.SDimType[] sdimArr = c.getSupportedSDim();
            boolean licensed = false;
            if (sdimArr != null && sdimArr.length > 0) {
                for (com.comsol.model.applapi.SDimType sd : sdimArr) {
                    if (sd == null) continue;
                    String sdName = sd.name();
                    sdims.add(sdName);
                    com.comsol.util.license.LicenseType[][] reqs = null;
                    try {
                        reqs = c.getLicenseRequirements(sd);
                    } catch (Throwable ignored) {}
                    licenseRequirements.put(sdName, reqsToLists(reqs));
                    if (!checkLicenses || isRequirementsSatisfied(reqs, productCache)) {
                        licensedSdims.add(sdName);
                    } else {
                        collectMissingLicenses(reqs, productCache, missingSet);
                    }
                    try {
                        int[] eds = c.getAllowedEDims(sd.getNSDim());
                        if (eds != null) {
                            for (int ed : eds) edimSet.add(Integer.valueOf(ed));
                        }
                    } catch (Throwable ignored) {}
                }
                licensed = !licensedSdims.isEmpty();
            } else {
                com.comsol.util.license.LicenseType[][] reqs = null;
                try {
                    reqs = c.getLicenseRequirements(null);
                } catch (Throwable ignored) {}
                licenseRequirements.put("ALL", reqsToLists(reqs));
                licensed = !checkLicenses || isRequirementsSatisfied(reqs, productCache);
                if (!licensed) {
                    collectMissingLicenses(reqs, productCache, missingSet);
                }
                for (int d = 0; d <= 3; d++) {
                    try {
                        int[] eds = c.getAllowedEDims(d);
                        if (eds != null) {
                            for (int ed : eds) edimSet.add(Integer.valueOf(ed));
                        }
                    } catch (Throwable ignored) {}
                }
            }
            List<String> missingLicenses = licensed ? Collections.<String>emptyList() : new ArrayList<>(missingSet);
            List<Integer> allowedEdims = new ArrayList<>(edimSet);
            boolean sdimUnrestricted = sdims.isEmpty();
            String visStatus = computeVisibilityStatus(isHidden, isDeprecated, isReplaced, isDevelop);
            List<String> ctxReqs = computeContextRequirements(sdims, false, Collections.<String>emptyList(), reqPhysics, hideReason);

            Map<String, Object> pre = buildPreconditionsPayload(
                safeStr(c.getID()), "multiphysics_coupling", visStatus,
                isHidden, isHiddenInWizard, isPubliclyHidden, isDevelop, isDeprecated, isReplaced,
                hideReason, licensed, licenseRequirements, missingLicenses, sdims, licensedSdims,
                sdimUnrestricted, reqPhysics, Collections.<String>emptyList(),
                ctxReqs, allowedEdims, licensed,
                buildInformationalWarnings(isHidden, isDevelop, isDeprecated, isReplaced, false, reference),
                buildCatalogBlockingReasons(licensed, missingLicenses, licenseRequirements)
            );

            Map<String, Object> item = new LinkedHashMap<>();
            item.put("id", safeStr(c.getID()));
            item.put("descr", safeStr(c.getDescr()));
            item.put("default_tag", safeStr(c.getDefaultIdentifier()));
            item.put("plugin", safeStr(c.getPluginName()));
            item.put("sdims", sdims);
            item.put("sdim_unrestricted", sdimUnrestricted);
            item.put("licensed_sdims", licensedSdims);
            item.put("license_requirements", licenseRequirements);
            item.put("missing_licenses", missingLicenses);
            item.put("licensed", licensed);
            item.put("required_physics", reqPhysics);
            item.put("optional_physics", optPhysics);
            item.put("required_physics_descriptions", reqPhysicsDescr);
            item.put("allowed_edims", allowedEdims);
            item.put("is_hidden", isHidden);
            item.put("is_publicly_hidden", isPubliclyHidden);
            item.put("is_hidden_in_wizard", isHiddenInWizard);
            item.put("is_deprecated", isDeprecated);
            item.put("is_replaced", isReplaced);
            item.put("is_develop", isDevelop);
            item.put("is_singleton", false);
            item.put("reference", reference);
            item.put("containing_physics_ids", Collections.<String>emptyList());
            item.put("hide_reason", hideReason);
            item.put("visibility_status", visStatus);
            item.put("context_requirements", ctxReqs);
            item.put("preconditions", pre);
            return item;
        }

        static String computeVisibilityStatus(boolean isHidden, boolean isDeprecated, boolean isReplaced, boolean isDevelop) {
            if (isDeprecated) return "deprecated";
            if (isReplaced) return "replaced";
            if (isDevelop) return "develop";
            if (isHidden) return "hidden";
            return "active";
        }

        static List<String> computeContextRequirements(
            List<String> sdims,
            boolean isSingleton,
            List<String> containingPhysics,
            List<String> reqPhysics,
            String hideReason
        ) {
            List<String> ctx = new ArrayList<>();
            if (isSingleton) ctx.add("singleton");
            if (sdims.size() == 1 && "ZEROD".equals(sdims.get(0))) {
                ctx.add("0d_no_geometry");
            } else if (!sdims.isEmpty()) {
                boolean allAxi = true;
                for (String sd : sdims) {
                    if (!sd.startsWith("AXI")) {
                        allAxi = false;
                        break;
                    }
                }
                if (allAxi) ctx.add("axisymmetric_only");
            }
            if (!containingPhysics.isEmpty()) ctx.add("preconfigured_multiphysics");
            if (!reqPhysics.isEmpty()) ctx.add("requires_host_physics");
            if (hideReason != null && !hideReason.isEmpty()) ctx.add("hide_reason:" + hideReason);
            return ctx;
        }

        static List<String> buildInformationalWarnings(
            boolean isHidden, boolean isDevelop, boolean isDeprecated, boolean isReplaced, boolean isPde, String reference
        ) {
            List<String> warnings = new ArrayList<>();
            if (isDeprecated) {
                warnings.add(
                    reference.isEmpty()
                        ? "Interface is marked deprecated in COMSOL 6.0"
                        : "Interface is marked deprecated in COMSOL 6.0 (ref: " + reference + ")"
                );
            }
            if (isReplaced) warnings.add(reference.isEmpty() ? "Interface is marked replaced" : "Interface is marked replaced (ref: " + reference + ")");
            if (isDevelop) warnings.add("Interface is marked develop");
            if (isHidden) warnings.add("Interface is hidden in Model Wizard");
            if (isPde) warnings.add("Low-level PDE/ODE interface");
            return warnings;
        }

        static List<Map<String, Object>> buildCatalogBlockingReasons(
            boolean licensed, List<String> missingLicenses, Map<String, List<List<String>>> licenseRequirements
        ) {
            if (licensed) return Collections.<Map<String, Object>>emptyList();
            Map<String, Object> reason = new LinkedHashMap<>();
            reason.put("code", "LICENSE_MISSING");
            reason.put("message", "Missing required COMSOL license module(s): " + missingLicenses);
            reason.put("remediation", "Ensure a license satisfying one of these clauses is available: " + licenseRequirements);
            return Collections.singletonList(reason);
        }

        static Map<String, Object> buildPreconditionsPayload(
            String interfaceId,
            String kind,
            String visibilityStatus,
            boolean isHidden,
            boolean isHiddenInWizard,
            boolean isPubliclyHidden,
            boolean isDevelop,
            boolean isDeprecated,
            boolean isReplaced,
            String hideReason,
            boolean licensed,
            Map<String, List<List<String>>> requiredLicenses,
            List<String> missingLicenses,
            List<String> supportedSdims,
            List<String> licensedSdims,
            boolean sdimUnrestricted,
            List<String> requiredPhysics,
            List<String> missingPhysics,
            List<String> contextRequirements,
            List<Integer> allowedEdims,
            boolean instantiableLocally,
            List<String> warnings,
            List<Map<String, Object>> blockingReasons
        ) {
            Map<String, Object> pre = new LinkedHashMap<>();
            pre.put("interface_id", interfaceId);
            pre.put("kind", kind);
            pre.put("visibility_status", visibilityStatus);
            pre.put("is_hidden", isHidden);
            pre.put("is_hidden_in_wizard", isHiddenInWizard);
            pre.put("is_publicly_hidden", isPubliclyHidden);
            pre.put("is_develop", isDevelop);
            pre.put("is_deprecated", isDeprecated);
            pre.put("is_replaced", isReplaced);
            pre.put("hide_reason", hideReason);
            pre.put("licensed", licensed);
            pre.put("required_licenses", requiredLicenses);
            pre.put("missing_licenses", missingLicenses);
            pre.put("supported_sdims", supportedSdims);
            pre.put("licensed_sdims", licensedSdims);
            pre.put("sdim_unrestricted", sdimUnrestricted);
            pre.put("required_physics", requiredPhysics);
            pre.put("missing_physics", missingPhysics);
            pre.put("context_requirements", contextRequirements);
            pre.put("allowed_edims", allowedEdims);
            pre.put("instantiable_locally", instantiableLocally);
            pre.put("warnings", warnings);
            pre.put("blocking_reasons", blockingReasons);
            return pre;
        }

        static List<List<String>> reqsToLists(com.comsol.util.license.LicenseType[][] reqs) {
            if (reqs == null || reqs.length == 0) {
                return Collections.<List<String>>emptyList();
            }
            List<List<String>> out = new ArrayList<>();
            for (com.comsol.util.license.LicenseType[] clause : reqs) {
                if (clause == null || clause.length == 0) continue;
                List<String> inner = new ArrayList<>();
                for (com.comsol.util.license.LicenseType lt : clause) {
                    if (lt != null) inner.add(lt.name());
                }
                if (!inner.isEmpty()) out.add(inner);
            }
            return out;
        }

        static void collectMissingLicenses(
            com.comsol.util.license.LicenseType[][] reqs,
            Map<String, Boolean> cache,
            Set<String> outMissing
        ) {
            if (reqs == null || reqs.length == 0) {
                if (!hasCachedProduct("COMSOL", cache)) {
                    outMissing.add("COMSOL");
                }
                return;
            }
            for (com.comsol.util.license.LicenseType[] clause : reqs) {
                if (clause == null || clause.length == 0) continue;
                boolean clauseOk = false;
                for (com.comsol.util.license.LicenseType lt : clause) {
                    if (lt != null && hasCachedProduct(lt.name(), cache)) {
                        clauseOk = true;
                        break;
                    }
                }
                if (!clauseOk) {
                    for (com.comsol.util.license.LicenseType lt : clause) {
                        if (lt != null) outMissing.add(lt.name());
                    }
                }
            }
        }

        static boolean hasCachedProduct(String name, Map<String, Boolean> cache) {
            Boolean cached = cache.get(name);
            if (cached != null) return cached.booleanValue();
            boolean val = false;
            try {
                val = ModelUtil.hasProduct(new String[]{name});
            } catch (Throwable ignored) {}
            cache.put(name, val);
            return val;
        }

        static boolean isRequirementsSatisfied(com.comsol.util.license.LicenseType[][] reqs, Map<String, Boolean> cache) {
            if (reqs == null || reqs.length == 0) {
                return hasCachedProduct("COMSOL", cache);
            }
            for (com.comsol.util.license.LicenseType[] clause : reqs) {
                if (clause == null || clause.length == 0) continue;
                boolean clauseOk = false;
                for (com.comsol.util.license.LicenseType lt : clause) {
                    if (lt != null && hasCachedProduct(lt.name(), cache)) {
                        clauseOk = true;
                        break;
                    }
                }
                if (!clauseOk) return false;
            }
            return true;
        }
    }

    /** Isolated helper class for single-interface precondition inspection in COMSOL 6.0. */
    static final class InterfaceInspector {
        @SuppressWarnings("unchecked")
        static Map<String, Object> inspect(Map<String, Object> query) {
            String interfaceId = asString(query.get("interface_id"), "").trim();
            if (interfaceId.isEmpty()) {
                throw new WorkflowFailure("INVALID_PARAMETER", "inspect_interface", 0, "inspect", "", "inspect-interface requires non-empty 'interface_id'", null);
            }
            String kind = asString(query.get("kind"), "auto").toLowerCase(Locale.ROOT);
            Integer reqSdim = asIntOrNull(query.get("sdim"));
            boolean axisymmetric = asBoolean(query.get("axisymmetric"), false);
            boolean checkLicenses = asBoolean(query.get("check_licenses"), true);

            List<String> activePhysics = null;
            if (query.containsKey("active_physics") && query.get("active_physics") instanceof List) {
                activePhysics = new ArrayList<>();
                for (Object o : (List<?>) query.get("active_physics")) {
                    if (o != null) activePhysics.add(String.valueOf(o));
                }
            }

            if (reqSdim != null && (reqSdim.intValue() < 0 || reqSdim.intValue() > 3)) {
                throw new WorkflowFailure("INVALID_PARAMETER", "inspect_interface", 0, "inspect", interfaceId, "sdim must be 0, 1, 2, or 3; got: " + reqSdim, null);
            }

            Map<String, Boolean> productCache = new LinkedHashMap<>();
            if (checkLicenses) {
                for (com.comsol.util.license.LicenseType lt : com.comsol.util.license.LicenseType.values()) {
                    String pname = lt.name();
                    boolean has = false;
                    try {
                        has = ModelUtil.hasProduct(new String[]{pname});
                    } catch (Throwable ignored) {}
                    productCache.put(pname, has);
                }
            }

            boolean searchPhysics = !"couplings".equals(kind) && !"multiphysics".equals(kind) && !"multiphysics_coupling".equals(kind);
            boolean searchCouplings = !"physics".equals(kind);

            com.comsol.model.applapi.ApplModeID matchedMode = null;
            if (searchPhysics) {
                com.comsol.model.applapi.ApplModeID[] allModes =
                    com.comsol.model.applapi.ApplModeCreatorManager.getAllIDs(new AllApplModesPredicate());
                if (allModes != null) {
                    for (com.comsol.model.applapi.ApplModeID m : allModes) {
                        if (interfaceId.equals(m.getID())) {
                            matchedMode = m;
                            break;
                        }
                    }
                }
            }

            com.comsol.model.applapi.MultiphysicsCouplingID matchedCoupling = null;
            if (matchedMode == null && searchCouplings) {
                com.comsol.model.applapi.MultiphysicsCouplingID[] allCouplings =
                    com.comsol.model.applapi.ApplModeCreatorManager.getAllCouplingIDs(new AllCouplingsPredicate());
                if (allCouplings != null) {
                    for (com.comsol.model.applapi.MultiphysicsCouplingID c : allCouplings) {
                        if (interfaceId.equals(c.getID())) {
                            matchedCoupling = c;
                            break;
                        }
                    }
                }
            }

            if (matchedMode == null && matchedCoupling == null) {
                Map<String, Object> unknownReason = new LinkedHashMap<>();
                unknownReason.put("code", "UNKNOWN_INTERFACE");
                unknownReason.put("message", "Interface '" + interfaceId + "' was not found in COMSOL 6.0 catalog");
                unknownReason.put("remediation", "Use discover-catalog with include_hidden=true and include_deprecated=true to list all valid IDs.");
                Map<String, Object> pre = CatalogDiscovery.buildPreconditionsPayload(
                    interfaceId, "unknown", "unknown",
                    false, false, false, false, false, false,
                    "", false, Collections.<String, List<List<String>>>emptyMap(), Collections.<String>emptyList(),
                    Collections.<String>emptyList(), Collections.<String>emptyList(), false,
                    Collections.<String>emptyList(), Collections.<String>emptyList(),
                    Collections.<String>emptyList(), Collections.<Integer>emptyList(), false,
                    Collections.<String>emptyList(), Collections.singletonList(unknownReason)
                );
                throw new WorkflowFailure(
                    "NODE_NOT_FOUND",
                    "inspect_interface",
                    0,
                    "inspect",
                    interfaceId,
                    "Interface '" + interfaceId + "' not found in COMSOL 6.0 catalog",
                    null,
                    toJson(pre)
                );
            }

            Map<String, Object> item = (matchedMode != null)
                ? CatalogDiscovery.buildPhysicsItem(matchedMode, checkLicenses, productCache)
                : CatalogDiscovery.buildCouplingItem(matchedCoupling, checkLicenses, productCache);
            String resolvedKind = (matchedMode != null) ? "physics" : "multiphysics_coupling";

            List<String> sdims = (List<String>) item.get("sdims");
            List<String> licensedSdims = (List<String>) item.get("licensed_sdims");
            Map<String, List<List<String>>> licenseRequirements = (Map<String, List<List<String>>>) item.get("license_requirements");
            List<String> missingLicenses = new ArrayList<>((List<String>) item.get("missing_licenses"));
            boolean preLicensed = ((Boolean) item.get("licensed")).booleanValue();
            List<String> reqPhysics = matchedCoupling != null ? (List<String>) item.get("required_physics") : Collections.<String>emptyList();
            List<String> missingPhysics = new ArrayList<>();
            List<Map<String, Object>> blockingReasons = new ArrayList<>();
            List<String> warnings = new ArrayList<>(
                CatalogDiscovery.buildInformationalWarnings(
                    ((Boolean) item.get("is_hidden")).booleanValue(),
                    ((Boolean) item.get("is_develop")).booleanValue(),
                    ((Boolean) item.get("is_deprecated")).booleanValue(),
                    ((Boolean) item.get("is_replaced")).booleanValue(),
                    matchedMode != null && ((Boolean) item.get("is_pde")).booleanValue(),
                    safeStr((String) item.get("reference"))
                )
            );

            String targetSdimName = null;
            if (reqSdim != null) {
                int d = reqSdim.intValue();
                if (d == 0) {
                    if (axisymmetric) {
                        Map<String, Object> br = new LinkedHashMap<>();
                        br.put("code", "SDIM_MISMATCH");
                        br.put("message", "Axisymmetric mode is not valid for 0D components");
                        br.put("remediation", "Set axisymmetric=false for dim=0, or use dim=1 or dim=2.");
                        blockingReasons.add(br);
                    }
                    targetSdimName = "ZEROD";
                } else if (d == 1) {
                    targetSdimName = axisymmetric ? "AXI1D" : "ONED";
                } else if (d == 2) {
                    targetSdimName = axisymmetric ? "AXI2D" : "TWOD";
                } else {
                    if (axisymmetric) {
                        Map<String, Object> br = new LinkedHashMap<>();
                        br.put("code", "SDIM_MISMATCH");
                        br.put("message", "Axisymmetric mode is not valid for 3D components");
                        br.put("remediation", "Set axisymmetric=false for dim=3, or use dim=1 or dim=2.");
                        blockingReasons.add(br);
                    }
                    targetSdimName = "THREED";
                }

                if (targetSdimName != null && !sdims.isEmpty() && !sdims.contains(targetSdimName)) {
                    Map<String, Object> br = new LinkedHashMap<>();
                    br.put("code", "SDIM_MISMATCH");
                    br.put("message", "Interface '" + interfaceId + "' does not support requested dimension '" + targetSdimName + "'; supported: " + sdims);
                    br.put("remediation", "Use a component with supported spatial dimension: " + sdims);
                    blockingReasons.add(br);
                } else if (checkLicenses && targetSdimName != null && !sdims.isEmpty()) {
                    com.comsol.model.applapi.SDimType targetSdEnum = com.comsol.model.applapi.SDimType.valueOf(targetSdimName);
                    com.comsol.util.license.LicenseType[][] reqs = null;
                    try {
                        reqs = (matchedMode != null) ? matchedMode.getLicenseRequirements(targetSdEnum) : matchedCoupling.getLicenseRequirements(targetSdEnum);
                    } catch (Throwable ignored) {}
                    if (!CatalogDiscovery.isRequirementsSatisfied(reqs, productCache)) {
                        preLicensed = false;
                        Set<String> sdimMissing = new LinkedHashSet<>();
                        CatalogDiscovery.collectMissingLicenses(reqs, productCache, sdimMissing);
                        missingLicenses = new ArrayList<>(sdimMissing);
                    }
                }
            }

            if (checkLicenses && !preLicensed) {
                Map<String, Object> br = new LinkedHashMap<>();
                br.put("code", "LICENSE_MISSING");
                br.put("message", "Missing required COMSOL license(s) for '" + interfaceId + "': " + missingLicenses);
                br.put("remediation", "Enable a license satisfying: " + licenseRequirements);
                blockingReasons.add(br);
            }

            if (matchedCoupling != null && activePhysics != null && !reqPhysics.isEmpty()) {
                Set<String> providedCapabilities = new LinkedHashSet<>();
                for (String ap : activePhysics) {
                    if (ap == null || ap.trim().isEmpty()) continue;
                    String trimmed = ap.trim();
                    providedCapabilities.add(trimmed);
                    providedCapabilities.add(trimmed.toLowerCase(Locale.ROOT));
                    try {
                        com.comsol.model.applapi.IApplMode iam = com.comsol.model.applapi.ApplModeCreatorManager.getInstance().create(trimmed);
                        if (iam != null) {
                            Collection<?> ctypes = iam.getCouplingInterfaceType(matchedCoupling.getID());
                            if (ctypes != null) {
                                for (Object ct : ctypes) {
                                    if (ct != null) {
                                        providedCapabilities.add(String.valueOf(ct));
                                        providedCapabilities.add(String.valueOf(ct).toLowerCase(Locale.ROOT));
                                    }
                                }
                            }
                            String[] supp = iam.getSupportedMultiphysicsCouplings();
                            if (supp != null) {
                                for (String sc : supp) {
                                    if (matchedCoupling.getID().equals(sc)) {
                                        providedCapabilities.add("__supports_coupling__");
                                    }
                                }
                            }
                        }
                    } catch (Throwable ignored) {}
                }
                for (String rp : reqPhysics) {
                    if (rp == null || rp.isEmpty()) continue;
                    if (!providedCapabilities.contains(rp) && !providedCapabilities.contains(rp.toLowerCase(Locale.ROOT))) {
                        missingPhysics.add(rp);
                    }
                }
                if (!missingPhysics.isEmpty()) {
                    Map<String, Object> br = new LinkedHashMap<>();
                    br.put("code", "REQUIRED_PHYSICS_MISSING");
                    br.put("message", "Coupling '" + interfaceId + "' requires host physics capabilities: " + missingPhysics + " (active: " + activePhysics + ")");
                    br.put("remediation", "Add the required physics interface(s) (" + item.get("required_physics_descriptions") + ") to the component first.");
                    blockingReasons.add(br);
                }
            }

            boolean instantiable = blockingReasons.isEmpty() && preLicensed;
            Map<String, Object> pre = CatalogDiscovery.buildPreconditionsPayload(
                interfaceId,
                resolvedKind,
                safeStr((String) item.get("visibility_status")),
                ((Boolean) item.get("is_hidden")).booleanValue(),
                ((Boolean) item.get("is_hidden_in_wizard")).booleanValue(),
                ((Boolean) item.get("is_publicly_hidden")).booleanValue(),
                ((Boolean) item.get("is_develop")).booleanValue(),
                ((Boolean) item.get("is_deprecated")).booleanValue(),
                ((Boolean) item.get("is_replaced")).booleanValue(),
                safeStr((String) item.get("hide_reason")),
                preLicensed,
                licenseRequirements,
                missingLicenses,
                sdims,
                licensedSdims,
                ((Boolean) item.get("sdim_unrestricted")).booleanValue(),
                reqPhysics,
                missingPhysics,
                (List<String>) item.get("context_requirements"),
                (List<Integer>) item.get("allowed_edims"),
                instantiable,
                warnings,
                blockingReasons
            );

            Map<String, Object> out = new LinkedHashMap<>(item);
            out.put("status", "SUCCESS");
            out.put("operation", "inspect_interface");
            out.put("kind", resolvedKind);
            out.put("preconditions", pre);
            return out;
        }
    }

    /** Zero-dependency recursive descent JSON parser. */
    static final class JsonParser {
        private final String src;
        private int pos;

        JsonParser(String src) {
            this.src = src;
            this.pos = 0;
        }

        static Object parse(String text) {
            if (text == null) {
                throw new IllegalArgumentException("JSON payload is null");
            }
            JsonParser parser = new JsonParser(text);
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
            Map<String, Object> map = new LinkedHashMap<>();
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
            List<Object> list = new ArrayList<>();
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

    // -----------------------------------------------------------------------
    // Helpers: tag lookup (6.0 has no ModelEntityList.hasTag), JSON, decoding
    // -----------------------------------------------------------------------

    private static boolean hasTag(String[] tags, String tag) {
        if (tags == null || tag == null) return false;
        for (int i = 0; i < tags.length; i++) {
            if (tag.equals(tags[i])) return true;
        }
        return false;
    }

    private static boolean isFinite(double d) {
        return !Double.isNaN(d) && !Double.isInfinite(d);
    }

    static String toJson(Object value) {
        if (value == null) return "null";
        if (value instanceof String) return ComsolBridge60.quote((String) value);
        if (value instanceof Boolean) return ((Boolean) value).booleanValue() ? "true" : "false";
        if (value instanceof Number) {
            double d = ((Number) value).doubleValue();
            if (!isFinite(d)) return "null";
            if (value instanceof Long || value instanceof Integer) return value.toString();
            return Double.toString(d);
        }
        if (value instanceof Map) {
            StringBuilder sb = new StringBuilder("{");
            boolean first = true;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                if (!first) sb.append(",");
                sb.append(ComsolBridge60.quote(String.valueOf(entry.getKey()))).append(":").append(toJson(entry.getValue()));
                first = false;
            }
            return sb.append("}").toString();
        }
        if (value instanceof Iterable) {
            StringBuilder sb = new StringBuilder("[");
            boolean first = true;
            for (Object item : (Iterable<?>) value) {
                if (!first) sb.append(",");
                sb.append(toJson(item));
                first = false;
            }
            return sb.append("]").toString();
        }
        if (value.getClass().isArray()) {
            StringBuilder sb = new StringBuilder("[");
            int len = java.lang.reflect.Array.getLength(value);
            for (int i = 0; i < len; i++) {
                if (i > 0) sb.append(",");
                sb.append(toJson(java.lang.reflect.Array.get(value, i)));
            }
            return sb.append("]").toString();
        }
        return ComsolBridge60.quote(value.toString());
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> decodeJsonObject(String arg) throws Exception {
        String raw = decodeBase64Text(arg);
        Object parsed = JsonParser.parse(raw);
        if (!(parsed instanceof Map)) {
            throw new IllegalArgumentException("Expected JSON object payload");
        }
        return (Map<String, Object>) parsed;
    }

    private static Object decodeJsonAny(String arg) throws Exception {
        String raw = decodeBase64Text(arg);
        return JsonParser.parse(raw);
    }

    private static String decodeBase64Text(String arg) throws Exception {
        if (arg == null) throw new IllegalArgumentException("Missing base64 JSON argument");
        String b64 = arg.startsWith("base64:") ? arg.substring(7) : arg;
        byte[] bytes = Base64.getDecoder().decode(b64);
        return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString();
    }

    private static String safeStr(String s) {
        return s != null ? s : "";
    }

    // -----------------------------------------------------------------------
    // 1. discover-catalog & inspect-interface
    // -----------------------------------------------------------------------

    public static void handleDiscoverCatalog(String optionsArg) {
        try {
            Map<String, Object> opts = (optionsArg == null || optionsArg.trim().isEmpty())
                ? Collections.<String, Object>emptyMap()
                : decodeJsonObject(optionsArg);
            boolean includeHidden = asBoolean(opts.get("include_hidden"), false);
            boolean includeDeprecated = asBoolean(opts.get("include_deprecated"), false);
            boolean checkLicenses = asBoolean(opts.get("check_licenses"), true);
            Map<String, Object> result = CatalogDiscovery.discover(includeHidden, includeDeprecated, checkLicenses);
            ComsolBridge60.emitResult(toJson(result));
        } catch (Throwable t) {
            ComsolBridge60.outputError(
                "COMSOL_CONNECTION_FAILED",
                "Catalog discovery failed: " + t.getMessage(),
                ComsolBridge60.getStackTrace(t)
            );
        }
    }

    public static void handleInspectInterface(String queryArg) {
        try {
            Map<String, Object> query = (queryArg == null || queryArg.trim().isEmpty())
                ? Collections.<String, Object>emptyMap()
                : decodeJsonObject(queryArg);
            Map<String, Object> result = InterfaceInspector.inspect(query);
            ComsolBridge60.emitResult(toJson(result));
        } catch (WorkflowFailure wf) {
            if (wf.preconditionsJson != null && !wf.preconditionsJson.isEmpty()) {
                ComsolBridge60.outputError(wf.errorCode, wf.getMessage(), ComsolBridge60.getStackTrace(wf), wf.preconditionsJson);
            } else {
                ComsolBridge60.outputError(wf.errorCode, wf.getMessage(), ComsolBridge60.getStackTrace(wf));
            }
        } catch (IllegalArgumentException e) {
            ComsolBridge60.outputError("INVALID_PARAMETER", "Invalid inspect-interface query: " + e.getMessage(), ComsolBridge60.getStackTrace(e));
        } catch (Throwable t) {
            ComsolBridge60.outputError(
                "COMSOL_CONNECTION_FAILED",
                "Interface inspection failed: " + t.getMessage(),
                ComsolBridge60.getStackTrace(t)
            );
        }
    }

    // -----------------------------------------------------------------------
    // 2. create-model
    // -----------------------------------------------------------------------

    public static void handleCreateModel(String outputMphPath, String specArg) {
        Model model = null;
        try {
            Map<String, Object> spec = decodeJsonObject(specArg);
            int dim = asInt(spec.get("dim"), 3);
            if (dim < 0 || dim > 3) {
                ComsolBridge60.outputError("INVALID_PARAMETER", "Model dimension must be 0, 1, 2, or 3; got: " + dim, "");
                return;
            }
            boolean axisymmetric = asBoolean(spec.get("axisymmetric"), false);
            if (axisymmetric && dim != 1 && dim != 2) {
                ComsolBridge60.outputError("INVALID_PARAMETER", "Axisymmetric mode is only valid for dim=1 or dim=2; got dim=" + dim, "");
                return;
            }
            String name = asString(spec.get("name"), "Model");
            String compTag = asString(spec.get("comp_tag"), "comp1");
            String geomTag = asString(spec.get("geom_tag"), "geom1");
            String meshTag = asString(spec.get("mesh_tag"), "mesh1");
            String lengthUnit = asString(spec.get("length_unit"), "m");

            ModelUtil.clear();
            model = ModelUtil.create("Model");
            model.label(name);
            ModelNode comp = model.component().create(compTag, true);
            if (dim > 0) {
                GeomSequence geom = comp.geom().create(geomTag, dim);
                geom.lengthUnit(lengthUnit);
                if (axisymmetric) {
                    geom.axisymmetric(true);
                }
                comp.mesh().create(meshTag, geomTag);
            }
            model.save(outputMphPath);

            Map<String, Object> out = new LinkedHashMap<>();
            out.put("status", "SUCCESS");
            out.put("operation", "create_model");
            out.put("output_model", outputMphPath);
            out.put("dim", dim);
            out.put("axisymmetric", axisymmetric);
            out.put("name", name);
            out.put("comp_tag", compTag);
            out.put("geom_tag", dim == 0 ? null : geomTag);
            out.put("mesh_tag", dim == 0 ? null : meshTag);
            out.put("length_unit", lengthUnit);
            ComsolBridge60.emitResult(toJson(out));
        } catch (IllegalArgumentException e) {
            ComsolBridge60.outputError("INVALID_PARAMETER", "Invalid create-model specification: " + e.getMessage(), ComsolBridge60.getStackTrace(e));
        } catch (Throwable t) {
            ComsolBridge60.outputError("MODEL_VALIDATION_FAILED", "Failed to create model: " + t.getMessage(), ComsolBridge60.getStackTrace(t));
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    // -----------------------------------------------------------------------
    // 3. run-workflow
    // -----------------------------------------------------------------------

    public static void handleRunWorkflow(String sourceMphOrDash, String outputMphOrDash, String workflowArg) {
        long tWorkflowStart = System.currentTimeMillis();
        Model model = null;
        try {
            Map<String, Object> plan = decodeJsonObject(workflowArg);
            String defaultCompTag = asString(plan.get("comp_tag"), "comp1");

            boolean isBlankSource = "-".equals(sourceMphOrDash);
            boolean isDiscardOutput = "-".equals(outputMphOrDash);

            ModelUtil.clear();
            if (isBlankSource) {
                model = ModelUtil.create("Model");
            } else {
                try {
                    model = ModelUtil.loadCopy("Model", sourceMphOrDash);
                } catch (Throwable loadErr) {
                    String msg = loadErr.getMessage() != null ? loadErr.getMessage() : "";
                    String lower = msg.toLowerCase(Locale.ROOT);
                    if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                        ComsolBridge60.outputError("MODEL_NOT_FOUND", "Source model file not found: " + sourceMphOrDash, ComsolBridge60.getStackTrace(loadErr));
                    } else {
                        ComsolBridge60.outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, ComsolBridge60.getStackTrace(loadErr));
                    }
                    return;
                }
            }

            Map<String, Object> stageResults = new LinkedHashMap<>();
            Map<String, Object> numericalResults = new LinkedHashMap<>();
            List<String> exportedFiles = new ArrayList<>();

            List<Map<String, Object>> modelOps = asListOfMaps(plan.get("model"));
            if (!modelOps.isEmpty()) {
                stageResults.put("model", runModelStage(model, defaultCompTag, modelOps));
            }

            Object rawParams = plan.get("parameters");
            if (rawParams != null) {
                stageResults.put("parameters", runParametersStage(model, rawParams));
            }

            List<Map<String, Object>> allFuncs = asListOfMaps(plan.get("functions"));
            List<Map<String, Object>> globalFuncs = new ArrayList<>();
            List<Map<String, Object>> compFuncs = new ArrayList<>();
            for (Map<String, Object> fnStep : allFuncs) {
                String ctag = asStringOrNull(fnStep.get("comp_tag"));
                if (ctag == null || ctag.trim().isEmpty()) {
                    globalFuncs.add(fnStep);
                } else {
                    compFuncs.add(fnStep);
                }
            }
            List<Map<String, Object>> funcResults = new ArrayList<>();
            if (!globalFuncs.isEmpty()) {
                funcResults.addAll(runFunctionsStage(model, globalFuncs));
            }

            List<Map<String, Object>> geomOps = asListOfMaps(plan.get("geometry"));
            if (!geomOps.isEmpty()) {
                stageResults.put("geometry", runGeometryStage(model, defaultCompTag, geomOps));
            }

            List<Map<String, Object>> extraDimOps = asListOfMaps(plan.get("extra_dims"));
            if (!extraDimOps.isEmpty()) {
                stageResults.put("extra_dims", runExtraDimsStage(model, defaultCompTag, extraDimOps));
            }

            if (!compFuncs.isEmpty()) {
                funcResults.addAll(runFunctionsStage(model, compFuncs));
            }
            if (!funcResults.isEmpty()) {
                stageResults.put("functions", funcResults);
            }

            List<Map<String, Object>> selOps = asListOfMaps(plan.get("selections"));
            if (!selOps.isEmpty()) {
                stageResults.put("selections", runSelectionsStage(model, defaultCompTag, selOps));
            }

            List<Map<String, Object>> csOps = asListOfMaps(plan.get("coord_systems"));
            if (!csOps.isEmpty()) {
                stageResults.put("coord_systems", runCoordSystemsStage(model, defaultCompTag, csOps));
            }

            List<Map<String, Object>> varOps = asListOfMaps(plan.get("variables"));
            if (!varOps.isEmpty()) {
                stageResults.put("variables", runVariablesStage(model, defaultCompTag, varOps));
            }

            List<Map<String, Object>> cplOps = asListOfMaps(plan.get("couplings"));
            if (!cplOps.isEmpty()) {
                stageResults.put("couplings", runCouplingsStage(model, defaultCompTag, cplOps));
            }

            List<Map<String, Object>> pairOps = asListOfMaps(plan.get("pairs"));
            if (!pairOps.isEmpty()) {
                stageResults.put("pairs", runPairsStage(model, defaultCompTag, pairOps));
            }

            List<Map<String, Object>> commonOps = asListOfMaps(plan.get("common"));
            if (!commonOps.isEmpty()) {
                stageResults.put("common", runCommonStage(model, defaultCompTag, commonOps));
            }

            List<Map<String, Object>> probeOps = asListOfMaps(plan.get("probes"));
            if (!probeOps.isEmpty()) {
                stageResults.put("probes", runProbesStage(model, defaultCompTag, probeOps));
            }

            List<Map<String, Object>> massPropOps = asListOfMaps(plan.get("mass_properties"));
            if (!massPropOps.isEmpty()) {
                stageResults.put("mass_properties", runMassPropertiesStage(model, defaultCompTag, massPropOps));
            }

            List<Map<String, Object>> viewOps = asListOfMaps(plan.get("views"));
            if (!viewOps.isEmpty()) {
                stageResults.put("views", runViewsStage(model, defaultCompTag, viewOps));
            }

            List<Map<String, Object>> thermoOps = asListOfMaps(plan.get("thermodynamics"));
            if (!thermoOps.isEmpty()) {
                stageResults.put("thermodynamics", runThermodynamicsStage(model, thermoOps));
            }

            List<Map<String, Object>> matOps = asListOfMaps(plan.get("materials"));
            if (!matOps.isEmpty()) {
                stageResults.put("materials", runMaterialsStage(model, defaultCompTag, matOps));
            }

            List<Map<String, Object>> physOps = asListOfMaps(plan.get("physics"));
            if (!physOps.isEmpty()) {
                stageResults.put("physics", runPhysicsStage(model, defaultCompTag, physOps));
            }

            List<Map<String, Object>> mpOps = asListOfMaps(plan.get("multiphysics"));
            if (!mpOps.isEmpty()) {
                stageResults.put("multiphysics", runMultiphysicsStage(model, defaultCompTag, mpOps));
            }

            List<Map<String, Object>> meshOps = asListOfMaps(plan.get("mesh"));
            if (!meshOps.isEmpty()) {
                stageResults.put("mesh", runMeshStage(model, defaultCompTag, meshOps));
            }

            List<Map<String, Object>> studyOps = asListOfMaps(plan.get("study"));
            if (!studyOps.isEmpty()) {
                stageResults.put("study", runStudyStage(model, studyOps));
            }

            List<Map<String, Object>> solSeqOps = asListOfMaps(plan.get("solver_sequences"));
            if (!solSeqOps.isEmpty()) {
                stageResults.put("solver_sequences", runSolverSequencesStage(model, solSeqOps));
            }

            List<Map<String, Object>> batchOps = asListOfMaps(plan.get("batch"));
            if (!batchOps.isEmpty()) {
                stageResults.put("batch", runBatchStage(model, batchOps));
            }

            List<Map<String, Object>> eventOps = asListOfMaps(plan.get("solver_events"));
            if (!eventOps.isEmpty()) {
                stageResults.put("solver_events", runSolverEventsStage(model, eventOps));
            }

            List<Map<String, Object>> reducedOps = asListOfMaps(plan.get("reduced_models"));
            if (!reducedOps.isEmpty()) {
                stageResults.put("reduced_models", runReducedModelsStage(model, reducedOps));
            }

            List<Map<String, Object>> extIntOps = asListOfMaps(plan.get("external_interfaces"));
            if (!extIntOps.isEmpty()) {
                stageResults.put("external_interfaces", runExternalInterfacesStage(model, extIntOps));
            }

            List<Map<String, Object>> femOps = asListOfMaps(plan.get("low_level_fem"));
            if (!femOps.isEmpty()) {
                stageResults.put("low_level_fem", runLowLevelFemStage(model, femOps));
            }

            List<Map<String, Object>> postOps = asListOfMaps(plan.get("postprocess"));
            if (!postOps.isEmpty()) {
                stageResults.put("postprocess", runPostprocessStage(model, defaultCompTag, postOps, numericalResults, exportedFiles));
            }

            List<Map<String, Object>> nodeOps = asListOfMaps(plan.get("node_ops"));
            if (!nodeOps.isEmpty()) {
                stageResults.put("node_ops", runNodeOpsStage(model, defaultCompTag, nodeOps));
            }

            if (!isDiscardOutput) {
                try {
                    model.save(outputMphOrDash);
                } catch (Throwable saveErr) {
                    throw new WorkflowFailure("MODEL_VALIDATION_FAILED", "save", 0, "save", "", "Failed to save output model to " + outputMphOrDash + ": " + saveErr.getMessage(), saveErr);
                }
            }

            long totalElapsedMs = System.currentTimeMillis() - tWorkflowStart;
            Map<String, Object> out = new LinkedHashMap<>();
            out.put("status", "SUCCESS");
            out.put("operation", "run_workflow");
            out.put("source_model", isBlankSource ? null : sourceMphOrDash);
            out.put("output_model", isDiscardOutput ? null : outputMphOrDash);
            out.put("stage_results", stageResults);
            out.put("numerical_results", numericalResults);
            out.put("exported_files", exportedFiles);
            out.put("elapsed_ms", totalElapsedMs);
            ComsolBridge60.emitResult(toJson(out));
        } catch (WorkflowFailure wf) {
            String prefix = "[stage=" + wf.stage + ", step_index=" + wf.stepIndex + ", action=" + wf.action + ", tag=" + wf.tag + "] ";
            if (wf.preconditionsJson != null && !wf.preconditionsJson.isEmpty()) {
                ComsolBridge60.outputError(wf.errorCode, prefix + wf.getMessage(), ComsolBridge60.getStackTrace(wf), wf.preconditionsJson);
            } else {
                ComsolBridge60.outputError(wf.errorCode, prefix + wf.getMessage(), ComsolBridge60.getStackTrace(wf));
            }
        } catch (IllegalArgumentException e) {
            ComsolBridge60.outputError("INVALID_PARAMETER", "Invalid workflow plan: " + e.getMessage(), ComsolBridge60.getStackTrace(e));
        } catch (Throwable t) {
            ComsolBridge60.outputError("SOLVER_FAILED", "Workflow execution failed: " + t.getMessage(), ComsolBridge60.getStackTrace(t));
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    // -----------------------------------------------------------------------
    // Subsystem 1: model
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runModelStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String tag = asString(step.get("tag"), asString(step.get("comp_tag"), ""));
            try {
                if ("set_metadata".equals(action)) {
                    if (step.get("title") != null) model.title(String.valueOf(step.get("title")));
                    if (step.get("description") != null) model.description(String.valueOf(step.get("description")));
                    if (step.get("author") != null) model.author(String.valueOf(step.get("author")));
                    if (step.get("version") != null) model.version(String.valueOf(step.get("version")));
                    if (step.get("comments") != null) model.comments(String.valueOf(step.get("comments")));
                    if (step.get("label") != null) model.label(String.valueOf(step.get("label")));
                    if (step.get("exclude_computed_data") != null) {
                        boolean ex = asBoolean(step.get("exclude_computed_data"), false);
                        model.excludeComputedDataInMph(ex);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("title", safeStr(model.title()));
                    item.put("label", safeStr(model.label()));
                    item.put("author", safeStr(model.author()));
                    item.put("version", safeStr(model.version()));
                    results.add(item);
                } else if ("unit_system".equals(action)) {
                    String baseSys = asString(step.get("base_system"), "");
                    if (baseSys.isEmpty()) {
                        throw new IllegalArgumentException("model unit_system requires 'base_system'");
                    }
                    List<String> validTags = Arrays.asList(model.unitSystem().builtInTags());
                    if (!validTags.contains(baseSys) && !hasTag(model.unitSystem().tags(), baseSys)) {
                        throw new WorkflowFailure("INVALID_UNIT", "model", i, action, baseSys, "Unknown unit system '" + baseSys + "'; built-ins: " + validTags, null);
                    }
                    String compTag = asStringOrNull(step.get("comp_tag"));
                    String readbackSys;
                    if (compTag != null && !compTag.isEmpty()) {
                        model.component(compTag).baseSystem(baseSys);
                        readbackSys = safeStr(model.component(compTag).baseSystem().tag());
                    } else {
                        model.baseSystem(baseSys);
                        readbackSys = safeStr(model.baseSystem().tag());
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("base_system", readbackSys);
                    if (compTag != null && !compTag.isEmpty()) item.put("comp_tag", compTag);
                    results.add(item);
                } else if ("create_component".equals(action)) {
                    String ctag = asString(step.get("comp_tag"), asString(step.get("tag"), defaultCompTag));
                    String compType = asStringOrNull(step.get("component_type"));
                    ModelNode comp;
                    if (hasTag(model.component().tags(), ctag)) {
                        comp = model.component(ctag);
                    } else if (compType != null && !compType.trim().isEmpty()) {
                        comp = model.component().create(ctag, compType.trim());
                    } else {
                        comp = model.component().create(ctag, true);
                    }
                    Integer dim = asIntOrNull(step.get("dim"));
                    boolean axi = asBoolean(step.get("axisymmetric"), false);
                    String explicitGeomTag = asStringOrNull(step.get("geom_tag"));
                    String explicitMeshTag = asStringOrNull(step.get("mesh_tag"));
                    String geomTag;
                    if (explicitGeomTag != null && !explicitGeomTag.isEmpty()) {
                        geomTag = explicitGeomTag;
                    } else if (comp.geom().tags().length > 0) {
                        geomTag = comp.geom().tags()[0];
                    } else {
                        geomTag = hasTag(model.geom().tags(), "geom1") ? model.geom().uniquetag("geom") : "geom1";
                    }
                    String meshTag;
                    if (explicitMeshTag != null && !explicitMeshTag.isEmpty()) {
                        meshTag = explicitMeshTag;
                    } else if (comp.mesh().tags().length > 0) {
                        meshTag = comp.mesh().tags()[0];
                    } else {
                        meshTag = hasTag(model.mesh().tags(), "mesh1") ? model.mesh().uniquetag("mesh") : "mesh1";
                    }
                    String lengthUnit = asString(step.get("length_unit"), "m");
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("comp_tag", comp.tag());
                    item.put("component_type", safeStr(comp.getType()));
                    if (dim != null) {
                        int d = dim.intValue();
                        if (d < 0 || d > 3) throw new IllegalArgumentException("dim must be 0..3; got " + d);
                        if (axi && d != 1 && d != 2) throw new IllegalArgumentException("axisymmetric requires dim 1 or 2");
                        if (d > 0) {
                            GeomSequence geom = hasTag(comp.geom().tags(), geomTag) ? comp.geom(geomTag) : comp.geom().create(geomTag, d);
                            geom.lengthUnit(lengthUnit);
                            if (axi) geom.axisymmetric(true);
                            MeshSequence mesh = hasTag(comp.mesh().tags(), meshTag) ? comp.mesh(meshTag) : comp.mesh().create(meshTag, geomTag);
                            item.put("geom_tag", geom.tag());
                            item.put("mesh_tag", mesh.tag());
                        }
                    }
                    results.add(item);
                } else if ("remove_component".equals(action)) {
                    String ctag = asString(step.get("comp_tag"), tag);
                    if (ctag.isEmpty()) throw new IllegalArgumentException("remove_component requires 'comp_tag' or 'tag'");
                    model.component().remove(ctag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("comp_tag", ctag);
                    results.add(item);
                } else if ("duplicate_component".equals(action)) {
                    String srcTag = asString(step.get("source_comp_tag"), "");
                    String dstTag = asString(step.get("comp_tag"), tag);
                    if (srcTag.isEmpty() || dstTag.isEmpty()) {
                        throw new IllegalArgumentException("duplicate_component requires 'source_comp_tag' and 'comp_tag'");
                    }
                    ModelNode dup = (ModelNode) model.component().duplicate(dstTag, srcTag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("source_comp_tag", srcTag);
                    item.put("comp_tag", dup.tag());
                    results.add(item);
                } else if ("file_resource".equals(action)) {
                    String sub = asString(step.get("sub_action"), "create");
                    if (tag.isEmpty()) throw new IllegalArgumentException("file_resource requires 'tag'");
                    if ("remove".equals(sub)) {
                        model.file().remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", sub);
                        item.put("tag", tag);
                        results.add(item);
                    } else {
                        FileResource fr = hasTag(model.file().tags(), tag)
                            ? model.file(tag)
                            : (FileResource) model.file().create(tag);
                        String resPath = asStringOrNull(step.get("resource_path"));
                        if (resPath != null && !resPath.isEmpty()) {
                            fr.resource(resPath);
                        }
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", sub);
                        item.put("tag", fr.tag());
                        item.put("resource", safeStr(fr.resource()));
                        results.add(item);
                    }
                } else if ("node_group".equals(action)) {
                    String sub = asString(step.get("sub_action"), "create");
                    if (tag.isEmpty()) throw new IllegalArgumentException("node_group requires 'tag'");
                    if ("remove".equals(sub)) {
                        model.nodeGroup().remove(tag);
                    } else if ("ungroup".equals(sub)) {
                        model.nodeGroup().ungroup(tag);
                    } else {
                        String rawCtx = asString(step.get("context"), "Definitions");
                        String context = normalizeNodeGroupContext(rawCtx);
                        String compTag = asString(step.get("comp_tag"), defaultCompTag);
                        NodeGroup ng;
                        if (hasTag(model.nodeGroup().tags(), tag)) {
                            ng = model.nodeGroup(tag);
                        } else if (!compTag.isEmpty() && hasTag(model.component().tags(), compTag) && !"GlobalDefinitions".equals(context) && !"Results".equals(context)) {
                            ng = model.nodeGroup().create(tag, context, compTag);
                        } else {
                            ng = model.nodeGroup().create(tag, context);
                        }
                        String[] members = toStringArray(step.get("members"));
                        if (members != null) {
                            for (String mtag : members) {
                                if (mtag != null && !mtag.isEmpty()) {
                                    ng.add(mtag);
                                }
                            }
                        }
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("sub_action", sub);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("history".equals(action)) {
                    String hact = asString(step.get("hist_action"), asString(step.get("sub_action"), "status"));
                    if ("enable".equals(hact)) {
                        model.hist().enable();
                    } else if ("disable".equals(hact)) {
                        model.hist().disable();
                    } else if ("clear".equals(hact)) {
                        model.hist().clear();
                    } else if ("complete".equals(hact)) {
                        boolean flag = asBoolean(step.get("complete_flag"), true);
                        model.hist().complete(flag);
                    } else if (!"status".equals(hact)) {
                        throw new IllegalArgumentException("Unknown history action: " + hact);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("hist_action", hact);
                    item.put("is_complete", model.hist().isComplete());
                    results.add(item);
                } else if ("save_point".equals(action)) {
                    String sub = asString(step.get("sub_action"), "create");
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("sub_action", sub);
                    if ("list".equals(sub)) {
                        item.put("tags", Arrays.asList(model.savePoint().tags()));
                    } else if ("remove".equals(sub)) {
                        if (tag.isEmpty()) throw new IllegalArgumentException("save_point remove requires 'tag'");
                        model.savePoint().remove(tag);
                        item.put("tag", tag);
                    } else {
                        if (tag.isEmpty()) throw new IllegalArgumentException("save_point create requires 'tag'");
                        if (!hasTag(model.savePoint().tags(), tag)) {
                            model.savePoint().create(tag);
                        }
                        item.put("tag", tag);
                    }
                    results.add(item);
                } else if ("envmap".equals(action)) {
                    throw new WorkflowFailure(
                        "API_UNSUPPORTED",
                        "model",
                        i,
                        action,
                        tag,
                        "Model.envmap() is not available in COMSOL 6.0.",
                        null
                    );
                } else if ("method_call".equals(action)) {
                    String sub = asString(step.get("sub_action"), "list_methods");
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("sub_action", sub);
                    if ("list_methods".equals(sub)) {
                        item.put("methods", Arrays.asList(model.methodCall().methods()));
                        item.put("tags", Arrays.asList(model.methodCall().tags()));
                    } else if ("remove".equals(sub)) {
                        if (tag.isEmpty()) throw new IllegalArgumentException("method_call remove requires 'tag'");
                        model.methodCall().remove(tag);
                        item.put("tag", tag);
                    } else if ("set_active".equals(sub)) {
                        MethodCallFeature mc = model.methodCall(tag);
                        mc.active(asBoolean(step.get("active"), true));
                        item.put("tag", mc.tag());
                        item.put("active", mc.isActive());
                    } else if ("load_file".equals(sub)) {
                        String fp = asString(step.get("file_path"), "");
                        MethodCallFeature mc = model.methodCall(tag);
                        mc.loadFile(fp);
                        item.put("tag", mc.tag());
                    } else if ("run".equals(sub)) {
                        MethodCallFeature mc = model.methodCall(tag);
                        mc.run();
                        item.put("tag", mc.tag());
                    } else {
                        if (tag.isEmpty()) throw new IllegalArgumentException("method_call requires 'tag'");
                        String mname = asString(step.get("method_name"), "");
                        MethodCallFeature mc;
                        if (hasTag(model.methodCall().tags(), tag)) {
                            mc = model.methodCall(tag);
                        } else {
                            if (mname.isEmpty()) throw new IllegalArgumentException("method_call create requires 'method_name'");
                            mc = model.methodCall().create(tag, mname);
                        }
                        applyProperties(mc, asMap(step.get("properties")));
                        if (step.get("active") instanceof Boolean) mc.active(((Boolean) step.get("active")).booleanValue());
                        item.put("tag", mc.tag());
                        item.put("method_name", safeStr(mc.methodName()));
                    }
                    results.add(item);
                } else if ("form".equals(action)) {
                    String sub = asString(step.get("sub_action"), "create");
                    if (tag.isEmpty() && !"list".equals(sub)) throw new IllegalArgumentException("form requires 'tag'");
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("sub_action", sub);
                    if ("list".equals(sub)) {
                        item.put("tags", Arrays.asList(model.form().tags()));
                    } else if ("remove".equals(sub)) {
                        model.form().remove(tag);
                        item.put("tag", tag);
                    } else if ("set_active".equals(sub)) {
                        FormFeature ff = model.form(tag);
                        ff.active(asBoolean(step.get("active"), true));
                        item.put("tag", ff.tag());
                        item.put("active", ff.isActive());
                    } else if ("update".equals(sub)) {
                        FormFeature ff = model.form(tag);
                        ff.update();
                        item.put("tag", ff.tag());
                    } else {
                        String ftype = asString(step.get("form_type"), asString(step.get("type"), ""));
                        FormFeature ff;
                        if (hasTag(model.form().tags(), tag)) {
                            ff = model.form(tag);
                        } else {
                            if (ftype.isEmpty()) throw new IllegalArgumentException("form create requires 'form_type'");
                            ff = model.form().create(tag, ftype);
                        }
                        applyProperties(ff, asMap(step.get("properties")));
                        if (step.get("active") instanceof Boolean) ff.active(((Boolean) step.get("active")).booleanValue());
                        item.put("tag", ff.tag());
                        item.put("type", safeStr(ff.getType()));
                    }
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown model action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                String code = (t instanceof IllegalArgumentException) ? "INVALID_PARAMETER" : "MODEL_VALIDATION_FAILED";
                throw new WorkflowFailure(code, "model", i, action, tag, "Model step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static String normalizeNodeGroupContext(String raw) {
        if (raw == null) return "Definitions";
        String key = raw.trim().toLowerCase(Locale.ROOT).replace("-", "_");
        if (key.isEmpty() || "definitions".equals(key)) return "Definitions";
        if ("global_definitions".equals(key) || "globaldefinitions".equals(key)) return "GlobalDefinitions";
        if ("geometry".equals(key)) return "Geometry";
        if ("material".equals(key) || "materials".equals(key)) return "Material";
        if ("physics".equals(key)) return "Physics";
        if ("results".equals(key) || "result".equals(key)) return "Results";
        return raw.trim();
    }

    // -----------------------------------------------------------------------
    // Subsystem 2: parameters
    // -----------------------------------------------------------------------

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> runParametersStage(Model model, Object rawParams) {
        if (rawParams instanceof List) {
            return runParameterActions(model, asListOfMaps(rawParams));
        }
        if (rawParams instanceof Map) {
            Map<String, Object> m = (Map<String, Object>) rawParams;
            if (m.get("actions") instanceof List) {
                return runParameterActions(model, asListOfMaps(m.get("actions")));
            }
            Map<String, Object> setMap = new LinkedHashMap<>();
            if (m.get("set") instanceof Map) {
                setMap.putAll((Map<String, Object>) m.get("set"));
            } else {
                setMap.putAll(m);
            }
            List<Map<String, Object>> results = new ArrayList<>();
            ModelParam param = model.param();
            int idx = 0;
            for (Map.Entry<String, Object> entry : setMap.entrySet()) {
                String name = entry.getKey();
                Object spec = entry.getValue();
                try {
                    String expr;
                    String descr = null;
                    if (spec instanceof Map) {
                        Map<String, Object> sm = (Map<String, Object>) spec;
                        expr = asString(sm.get("expr"), "");
                        if (sm.get("descr") != null) descr = String.valueOf(sm.get("descr"));
                    } else {
                        expr = spec != null ? String.valueOf(spec) : "";
                    }
                    if (expr.isEmpty()) {
                        throw new IllegalArgumentException("Empty parameter expression for " + name);
                    }
                    if (descr != null) {
                        param.set(name, expr, descr);
                    } else {
                        param.set(name, expr);
                    }
                    Double val = null;
                    String unit = "";
                    try { val = Double.valueOf(param.evaluate(name)); } catch (Throwable ignored) {}
                    try { unit = safeStr(param.evaluateUnit(name)); } catch (Throwable ignored) {}
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("name", name);
                    item.put("expr", safeStr(param.get(name)));
                    item.put("value", val);
                    item.put("unit", unit);
                    results.add(item);
                } catch (Throwable t) {
                    throw new WorkflowFailure("INVALID_PARAMETER", "parameters", idx, "set", name, "Failed setting parameter '" + name + "': " + t.getMessage(), t);
                }
                idx++;
            }
            return results;
        }
        throw new WorkflowFailure("INVALID_PARAMETER", "parameters", 0, "set", "", "parameters must be a JSON object or list", null);
    }

    private static List<Map<String, Object>> runParameterActions(Model model, List<Map<String, Object>> actions) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < actions.size(); i++) {
            Map<String, Object> step = actions.get(i);
            String action = asString(step.get("action"), "set");
            String group = asStringOrNull(step.get("group"));
            String name = asString(step.get("name"), "");
            try {
                boolean useGroup = group != null && !group.trim().isEmpty() && !"default".equals(group.trim());
                if ("create_group".equals(action)) {
                    String g = useGroup ? group.trim() : name;
                    if (g.isEmpty()) throw new IllegalArgumentException("create_group requires 'group'");
                    ModelParamGroup pg = hasTag(model.param().group().tags(), g)
                        ? model.param().group(g)
                        : model.param().group().create(g);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("group", pg.tag());
                    results.add(item);
                    continue;
                }
                if (useGroup) {
                    ModelParamGroup pg = hasTag(model.param().group().tags(), group.trim())
                        ? model.param().group(group.trim())
                        : model.param().group().create(group.trim());
                    if ("set".equals(action)) {
                        String expr = asString(step.get("expr"), "");
                        String descr = asStringOrNull(step.get("descr"));
                        if (name.isEmpty() || expr.isEmpty()) throw new IllegalArgumentException("Parameter set requires 'name' and 'expr'");
                        if (descr != null) pg.set(name, expr, descr);
                        else pg.set(name, expr);
                    } else if ("remove".equals(action)) {
                        pg.remove(name);
                    } else if ("rename".equals(action)) {
                        String newName = asString(step.get("new_name"), "");
                        pg.rename(name, newName);
                    } else if ("clear".equals(action)) {
                        pg.clear();
                    } else if ("load_file".equals(action)) {
                        pg.loadFile(asString(step.get("file_path"), ""));
                    } else if ("save_file".equals(action)) {
                        pg.saveFile(asString(step.get("file_path"), ""));
                    } else {
                        throw new IllegalArgumentException("Unknown parameter action: " + action);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("group", pg.tag());
                    item.put("name", name);
                    results.add(item);
                } else {
                    ModelParam p = model.param();
                    if ("set".equals(action)) {
                        String expr = asString(step.get("expr"), "");
                        String descr = asStringOrNull(step.get("descr"));
                        if (name.isEmpty() || expr.isEmpty()) throw new IllegalArgumentException("Parameter set requires 'name' and 'expr'");
                        if (descr != null) p.set(name, expr, descr);
                        else p.set(name, expr);
                    } else if ("remove".equals(action)) {
                        p.remove(name);
                    } else if ("rename".equals(action)) {
                        String newName = asString(step.get("new_name"), "");
                        p.rename(name, newName);
                    } else if ("clear".equals(action)) {
                        p.clear();
                    } else if ("load_file".equals(action)) {
                        p.loadFile(asString(step.get("file_path"), ""));
                    } else if ("save_file".equals(action)) {
                        p.saveFile(asString(step.get("file_path"), ""));
                    } else {
                        throw new IllegalArgumentException("Unknown parameter action: " + action);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("group", "default");
                    item.put("name", name);
                    results.add(item);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "parameters", i, action, name, "Parameter action failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 3/5: functions
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runFunctionsStage(Model model, List<Map<String, Object>> funcs) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < funcs.size(); i++) {
            Map<String, Object> step = funcs.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "");
            String compTag = asStringOrNull(step.get("comp_tag"));
            try {
                if (tag.isEmpty()) {
                    throw new IllegalArgumentException("Function step requires 'tag'");
                }
                FunctionFeatureList flist = (compTag != null && !compTag.isEmpty())
                    ? model.component(compTag).func()
                    : model.func();
                if ("remove".equals(action)) {
                    flist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    FunctionFeature fn = (compTag != null && !compTag.isEmpty()) ? model.component(compTag).func(tag) : model.func(tag);
                    boolean active = asBoolean(step.get("active"), true);
                    fn.active(active);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", fn.tag());
                    item.put("active", fn.isActive());
                    results.add(item);
                } else if ("modify".equals(action)) {
                    FunctionFeature fn = (compTag != null && !compTag.isEmpty()) ? model.component(compTag).func(tag) : model.func(tag);
                    applyProperties(fn, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", fn.tag());
                    item.put("type", safeStr(fn.getType()));
                    results.add(item);
                } else if ("import_data".equals(action)) {
                    FunctionFeature fn = hasTag(flist.tags(), tag)
                        ? ((compTag != null && !compTag.isEmpty()) ? model.component(compTag).func(tag) : model.func(tag))
                        : flist.create(tag, type.isEmpty() ? "Interpolation" : type);
                    applyProperties(fn, asMap(step.get("properties")));
                    String filePath = asStringOrNull(step.get("file_path"));
                    if (filePath != null && !filePath.isEmpty()) {
                        fn.importData(filePath);
                    } else {
                        fn.importData();
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", fn.tag());
                    item.put("type", safeStr(fn.getType()));
                    results.add(item);
                } else {
                    if (type.isEmpty()) {
                        throw new IllegalArgumentException("Function create requires 'type'");
                    }
                    FunctionFeature fn = hasTag(flist.tags(), tag)
                        ? ((compTag != null && !compTag.isEmpty()) ? model.component(compTag).func(tag) : model.func(tag))
                        : flist.create(tag, type);
                    applyProperties(fn, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) {
                        fn.active(((Boolean) step.get("active")).booleanValue());
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", fn.tag());
                    item.put("type", safeStr(fn.getType()));
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "functions", i, action, tag, "Function step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 4: geometry
    // -----------------------------------------------------------------------

    private static String resolveCompGeomTag(ModelNode comp, Map<String, Object> step) {
        String explicit = asStringOrNull(step.get("geom_tag"));
        if (explicit != null && !explicit.isEmpty()) return explicit;
        if (comp != null) {
            if (hasTag(comp.geom().tags(), "geom1")) return "geom1";
            String[] gtags = comp.geom().tags();
            if (gtags != null && gtags.length > 0) return gtags[0];
        }
        return "geom1";
    }

    private static String resolveCompMeshTag(ModelNode comp, Map<String, Object> step, String stepTag) {
        String explicit = asStringOrNull(step.get("mesh_tag"));
        if (explicit != null && !explicit.isEmpty()) return explicit;
        if (stepTag != null && !stepTag.isEmpty()) return stepTag;
        if (comp != null) {
            if (hasTag(comp.mesh().tags(), "mesh1")) return "mesh1";
            String[] mtags = comp.mesh().tags();
            if (mtags != null && mtags.length > 0) return mtags[0];
        }
        return "mesh1";
    }

    private static List<Map<String, Object>> runGeometryStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String tag = asString(step.get("tag"), "");
            String compTag = asString(step.get("comp_tag"), defaultCompTag);
            String geomTag = resolveCompGeomTag(hasTag(model.component().tags(), compTag) ? model.component(compTag) : null, step);
            try {
                if ("create_component".equals(action)) {
                    int dim = asInt(step.get("dim"), 3);
                    if (dim < 0 || dim > 3) {
                        throw new IllegalArgumentException("Geometry dim must be 0, 1, 2, or 3; got " + dim);
                    }
                    boolean axi = asBoolean(step.get("axisymmetric"), false);
                    if (axi && dim != 1 && dim != 2) {
                        throw new IllegalArgumentException("Axisymmetric geometry is only valid for dim=1 or dim=2");
                    }
                    String lengthUnit = asString(step.get("length_unit"), "m");
                    ModelNode comp = hasTag(model.component().tags(), compTag)
                        ? model.component(compTag)
                        : model.component().create(compTag, true);
                    String explicitGeomTag = asStringOrNull(step.get("geom_tag"));
                    String createGeomTag;
                    if (explicitGeomTag != null && !explicitGeomTag.isEmpty()) {
                        createGeomTag = explicitGeomTag;
                    } else if (comp.geom().tags().length > 0) {
                        createGeomTag = comp.geom().tags()[0];
                    } else {
                        createGeomTag = hasTag(model.geom().tags(), "geom1") ? model.geom().uniquetag("geom") : "geom1";
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("comp_tag", comp.tag());
                    item.put("dim", dim);
                    item.put("axisymmetric", axi);
                    if (dim > 0) {
                        GeomSequence geom = hasTag(comp.geom().tags(), createGeomTag)
                            ? comp.geom(createGeomTag)
                            : comp.geom().create(createGeomTag, dim);
                        geom.lengthUnit(lengthUnit);
                        if (axi) {
                            geom.axisymmetric(true);
                        }
                        item.put("geom_tag", geom.tag());
                        item.put("dim", geom.getSDim());
                        item.put("axisymmetric", geom.isAxisymmetric());
                        item.put("length_unit", geom.lengthUnit());
                    } else {
                        item.put("geom_tag", null);
                        item.put("length_unit", lengthUnit);
                    }
                    results.add(item);
                } else if ("primitive".equals(action)) {
                    String type = asString(step.get("type"), "");
                    if (tag.isEmpty() || type.isEmpty()) {
                        throw new IllegalArgumentException("Geometry primitive requires 'tag' and 'type'");
                    }
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    GeomFeature gf = hasTag(geom.feature().tags(), tag)
                        ? geom.feature(tag)
                        : geom.create(tag, type);
                    String[] input = toStringArray(step.get("input"));
                    if (input != null && input.length > 0) {
                        gf.selection("input").set(input);
                    }
                    String[] input2 = toStringArray(step.get("input2"));
                    if (input2 != null && input2.length > 0) {
                        gf.selection("input2").set(input2);
                    }
                    applyProperties(gf, asMap(step.get("properties")));
                    List<Map<String, Object>> wpOps = asListOfMaps(step.get("wp_features"));
                    List<Map<String, Object>> wpSummary = new ArrayList<>();
                    if (!wpOps.isEmpty()) {
                        GeomSequence wpGeom = gf.geom();
                        for (Map<String, Object> wstep : wpOps) {
                            String waction = asString(wstep.get("action"), "primitive");
                            String wtag = asString(wstep.get("tag"), "");
                            String wtype = asString(wstep.get("type"), asString(wstep.get("op"), ""));
                            if ("remove_feature".equals(waction)) {
                                wpGeom.feature().remove(wtag);
                                Map<String, Object> wi = new LinkedHashMap<>();
                                wi.put("action", waction);
                                wi.put("tag", wtag);
                                wpSummary.add(wi);
                            } else if ("set_active".equals(waction)) {
                                GeomFeature wgf = wpGeom.feature(wtag);
                                wgf.active(asBoolean(wstep.get("active"), true));
                                Map<String, Object> wi = new LinkedHashMap<>();
                                wi.put("action", waction);
                                wi.put("tag", wgf.tag());
                                wi.put("active", wgf.isActive());
                                wpSummary.add(wi);
                            } else if ("modify_feature".equals(waction)) {
                                GeomFeature wgf = wpGeom.feature(wtag);
                                applyProperties(wgf, asMap(wstep.get("properties")));
                                Map<String, Object> wi = new LinkedHashMap<>();
                                wi.put("action", waction);
                                wi.put("tag", wgf.tag());
                                wpSummary.add(wi);
                            } else {
                                if (wtag.isEmpty() || wtype.isEmpty()) {
                                    throw new IllegalArgumentException("WorkPlane wp_feature requires 'tag' and 'type'");
                                }
                                GeomFeature wgf = hasTag(wpGeom.feature().tags(), wtag)
                                    ? wpGeom.feature(wtag)
                                    : wpGeom.create(wtag, wtype);
                                String[] winput = toStringArray(wstep.get("input"));
                                if (winput != null && winput.length > 0) wgf.selection("input").set(winput);
                                String[] winput2 = toStringArray(wstep.get("input2"));
                                if (winput2 != null && winput2.length > 0) wgf.selection("input2").set(winput2);
                                applyProperties(wgf, asMap(wstep.get("properties")));
                                Map<String, Object> wi = new LinkedHashMap<>();
                                wi.put("action", waction);
                                wi.put("tag", wgf.tag());
                                wi.put("type", safeStr(wgf.getType()));
                                wpSummary.add(wi);
                            }
                        }
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", gf.tag());
                    item.put("type", safeStr(gf.getType()));
                    if (!wpSummary.isEmpty()) item.put("wp_features", wpSummary);
                    results.add(item);
                } else if ("boolean".equals(action)) {
                    String op = asString(step.get("op"), asString(step.get("type"), ""));
                    if (tag.isEmpty() || op.isEmpty()) {
                        throw new IllegalArgumentException("Geometry boolean requires 'tag' and 'op'");
                    }
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    GeomFeature bf = hasTag(geom.feature().tags(), tag)
                        ? geom.feature(tag)
                        : geom.create(tag, op);
                    String[] input = toStringArray(step.get("input"));
                    if (input != null && input.length > 0) {
                        bf.selection("input").set(input);
                    }
                    String[] input2 = toStringArray(step.get("input2"));
                    if (input2 != null && input2.length > 0) {
                        bf.selection("input2").set(input2);
                    }
                    applyProperties(bf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", bf.tag());
                    item.put("op", safeStr(bf.getType()));
                    results.add(item);
                } else if ("selection".equals(action)) {
                    String kind = asString(step.get("kind"), "Explicit");
                    if (tag.isEmpty()) {
                        throw new IllegalArgumentException("Geometry selection requires 'tag'");
                    }
                    ModelNode comp = model.component(compTag);
                    SelectionFeature sel = hasTag(comp.selection().tags(), tag)
                        ? comp.selection(tag)
                        : comp.selection().create(tag, kind);
                    Integer edim = asIntOrNull(step.get("entity_dim"));
                    if (edim != null) {
                        if ("Explicit".equalsIgnoreCase(safeStr(sel.getType()))) {
                            sel.geom(geomTag, edim.intValue());
                        } else if (sel.hasProperty("entitydim")) {
                            sel.set("entitydim", edim.intValue());
                        } else {
                            try { sel.geom(geomTag, edim.intValue()); } catch (Throwable ignored) {}
                        }
                    }
                    int[] ents = toIntArray(step.get("entities"));
                    if (ents != null && ents.length > 0) {
                        sel.set(ents);
                    }
                    applyProperties(sel, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sel.tag());
                    item.put("kind", safeStr(sel.getType()));
                    try {
                        item.put("entities", readSelectionEntities(sel));
                    } catch (Throwable ignored) {
                        item.put("entities", Collections.emptyList());
                    }
                    results.add(item);
                } else if ("geom_selection".equals(action)) {
                    String kind = asString(step.get("kind"), "ExplicitSelection");
                    if (tag.isEmpty()) throw new IllegalArgumentException("geom_selection requires 'tag'");
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    GeomObjectSelectionFeature gsel = hasTag(geom.selection().tags(), tag)
                        ? geom.selection(tag)
                        : geom.selection().create(tag, kind);
                    Integer edim = asIntOrNull(step.get("entity_dim"));
                    if (edim != null) gsel.init(edim.intValue());
                    String[] objs = toStringArray(step.get("input"));
                    int[] ents = toIntArray(step.get("entities"));
                    if (objs != null && objs.length > 0 && ents != null && ents.length > 0) {
                        for (String obj : objs) {
                            if (edim != null) gsel.add(obj, edim.intValue(), ents);
                            else gsel.add(obj, ents);
                        }
                    } else if (objs != null && objs.length > 0) {
                        gsel.set(objs);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", gsel.tag());
                    results.add(item);
                } else if ("modify_feature".equals(action)) {
                    if (tag.isEmpty()) throw new IllegalArgumentException("modify_feature requires 'tag'");
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    GeomFeature gf = geom.feature(tag);
                    applyProperties(gf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", gf.tag());
                    item.put("type", safeStr(gf.getType()));
                    results.add(item);
                } else if ("remove_feature".equals(action)) {
                    if (tag.isEmpty()) throw new IllegalArgumentException("remove_feature requires 'tag'");
                    model.component(compTag).geom(geomTag).feature().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    if (tag.isEmpty()) throw new IllegalArgumentException("set_active requires 'tag'");
                    GeomFeature gf = model.component(compTag).geom(geomTag).feature(tag);
                    boolean active = asBoolean(step.get("active"), true);
                    gf.active(active);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", gf.tag());
                    item.put("active", gf.isActive());
                    results.add(item);
                } else if ("set_assembly".equals(action)) {
                    String assemblyAction = asString(step.get("assembly_action"), "assembly");
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    GeomFeature fin = hasTag(geom.feature().tags(), "fin") ? geom.feature("fin") : geom.create("fin", "Finalize");
                    fin.set("action", assemblyAction);
                    applyProperties(fin, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", fin.tag());
                    item.put("assembly_action", assemblyAction);
                    results.add(item);
                } else if ("measure".equals(action)) {
                    // COMSOL 6.0 GeomMeasureFinal exposes getVolume, getBoundaryVolume, getBoundingBox, getNEntities
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    GeomMeasureFinal gm = geom.measureFinal();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("geom_tag", geom.tag());
                    try { item.put("volume", Double.valueOf(safeFinite(gm.getVolume()))); } catch (Throwable ignored) {}
                    try { item.put("boundary_volume", Double.valueOf(safeFinite(gm.getBoundaryVolume()))); } catch (Throwable ignored) {}
                    try { item.put("bounding_box", gm.getBoundingBox()); } catch (Throwable ignored) {}
                    try { item.put("n_entities", gm.getNEntities()); } catch (Throwable ignored) {}
                    results.add(item);
                } else if ("export".equals(action)) {
                    String outputPath = asString(step.get("output_path"), "");
                    if (outputPath.isEmpty()) throw new IllegalArgumentException("Geometry export requires 'output_path'");
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    String etype = asStringOrNull(step.get("type"));
                    if (etype != null && !etype.isEmpty()) {
                        throw new WorkflowFailure(
                            "API_UNSUPPORTED",
                            "geometry",
                            i,
                            action,
                            tag,
                            "GeomExport.setType() is not available in COMSOL 6.0; omit 'type' so format is inferred from output_path extension.",
                            null
                        );
                    }
                    geom.export(outputPath);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("geom_tag", geom.tag());
                    item.put("output_path", outputPath);
                    results.add(item);
                } else if ("run".equals(action) || "run_pre".equals(action) || "run_all".equals(action)) {
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    if ("run_pre".equals(action)) {
                        if (tag.isEmpty()) throw new IllegalArgumentException("Geometry run_pre requires 'tag'");
                        geom.runPre(tag);
                    } else if ("run_all".equals(action)) {
                        geom.runAll();
                    } else {
                        geom.run();
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("geom_tag", geom.tag());
                    item.put("sdim", geom.getSDim());
                    item.put("n_domains", geom.getNDomains());
                    item.put("n_boundaries", geom.getNBoundaries());
                    item.put("n_edges", geom.getNEdges());
                    item.put("n_vertices", geom.getNVertices());
                    try {
                        item.put("bounding_box", geom.getBoundingBox());
                    } catch (Throwable ignored) {
                        item.put("bounding_box", Collections.emptyList());
                    }
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown geometry action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                String code = (t instanceof IllegalArgumentException) ? "INVALID_PARAMETER" : "MODEL_VALIDATION_FAILED";
                throw new WorkflowFailure(code, "geometry", i, action, tag, "Geometry step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 6: selections
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runSelectionsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String scope = asString(step.get("scope"), "component");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            String geomTag = asString(step.get("geom_tag"), "geom1");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("Selection step requires 'tag'");
                if ("geom".equals(scope)) {
                    GeomSequence geom = model.component(compTag).geom(geomTag);
                    if ("remove".equals(action)) {
                        geom.selection().remove(tag);
                    } else if ("set_active".equals(action)) {
                        geom.selection(tag).active(asBoolean(step.get("active"), true));
                    } else {
                        String kind = asString(step.get("kind"), "ExplicitSelection");
                        GeomObjectSelectionFeature gsel = hasTag(geom.selection().tags(), tag)
                            ? geom.selection(tag)
                            : geom.selection().create(tag, kind);
                        Integer edim = asIntOrNull(step.get("entity_dim"));
                        if (edim != null) gsel.init(edim.intValue());
                        if (step.get("active") instanceof Boolean) gsel.active(((Boolean) step.get("active")).booleanValue());
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("scope", scope);
                    item.put("tag", tag);
                    results.add(item);
                } else {
                    boolean useModelScope = "model".equals(scope) || compTag.isEmpty();
                    SelectionList slist = useModelScope ? model.selection() : model.component(compTag).selection();
                    if ("remove".equals(action)) {
                        slist.remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("scope", scope);
                        item.put("tag", tag);
                        results.add(item);
                    } else if ("set_active".equals(action)) {
                        SelectionFeature sf = (SelectionFeature) slist.get(tag);
                        sf.active(asBoolean(step.get("active"), true));
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("scope", scope);
                        item.put("tag", sf.tag());
                        item.put("active", sf.isActive());
                        results.add(item);
                    } else {
                        String kind = asString(step.get("kind"), "Explicit");
                        SelectionFeature sf = hasTag(slist.tags(), tag)
                            ? (SelectionFeature) slist.get(tag)
                            : slist.create(tag, kind);
                        Integer edim = asIntOrNull(step.get("entity_dim"));
                        if (edim != null) {
                            if ("Explicit".equalsIgnoreCase(safeStr(sf.getType()))) {
                                sf.geom(geomTag, edim.intValue());
                            } else if (sf.hasProperty("entitydim")) {
                                sf.set("entitydim", edim.intValue());
                            } else {
                                try { sf.geom(geomTag, edim.intValue()); } catch (Throwable ignored) {}
                            }
                        }
                        int[] ents = toIntArray(step.get("entities"));
                        if (ents != null && ents.length > 0) sf.set(ents);
                        applyProperties(sf, asMap(step.get("properties")));
                        if (step.get("active") instanceof Boolean) sf.active(((Boolean) step.get("active")).booleanValue());
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("scope", scope);
                        item.put("tag", sf.tag());
                        item.put("kind", safeStr(sf.getType()));
                        try { item.put("entities", readSelectionEntities(sf)); } catch (Throwable ignored) {}
                        results.add(item);
                    }
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "selections", i, action, tag, "Selection step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 7: coord_systems
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runCoordSystemsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "Cylindrical");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            String geomTag = asString(step.get("geom_tag"), "geom1");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("coord_systems step requires 'tag'");
                CoordsysList clist = !compTag.isEmpty() ? model.component(compTag).coordSystem() : model.coordSystem();
                if ("remove".equals(action)) {
                    clist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    Coordsys cs = (Coordsys) clist.get(tag);
                    cs.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", cs.tag());
                    item.put("active", cs.isActive());
                    results.add(item);
                } else {
                    Coordsys cs = hasTag(clist.tags(), tag)
                        ? (Coordsys) clist.get(tag)
                        : clist.create(tag, geomTag, type);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(cs.selection(), selSpec, geomTag);
                    applyProperties(cs, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) cs.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", cs.tag());
                    item.put("type", safeStr(cs.getType()));
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "coord_systems", i, action, tag, "Coordinate system step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 8: variables
    // -----------------------------------------------------------------------

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> runVariablesStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("variables step requires 'tag'");
                ExprList vlist = !compTag.isEmpty()
                    ? model.component(compTag).variable()
                    : model.variable();
                if ("remove".equals(action)) {
                    vlist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    Expr ex = (Expr) vlist.get(tag);
                    ex.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", ex.tag());
                    item.put("active", ex.isActive());
                    results.add(item);
                } else {
                    Expr ex = hasTag(vlist.tags(), tag) ? (Expr) vlist.get(tag) : (Expr) vlist.create(tag);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(ex.selection(), selSpec, null);
                    if ("remove_var".equals(action)) {
                        String[] rnames = toStringArray(step.get("remove_names"));
                        if (rnames != null) {
                            for (String rn : rnames) ex.remove(rn);
                        }
                    } else {
                        Map<String, Object> vars = asMap(step.get("variables"));
                        for (Map.Entry<String, Object> ve : vars.entrySet()) {
                            String vname = ve.getKey();
                            Object vval = ve.getValue();
                            if (vval instanceof Map) {
                                Map<String, Object> vm = (Map<String, Object>) vval;
                                String vexpr = asString(vm.get("expr"), "");
                                String vdescr = asStringOrNull(vm.get("descr"));
                                if (vdescr != null) ex.set(vname, vexpr, vdescr);
                                else ex.set(vname, vexpr);
                            } else {
                                ex.set(vname, String.valueOf(vval));
                            }
                        }
                    }
                    if (step.get("active") instanceof Boolean) ex.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", ex.tag());
                    item.put("varnames", Arrays.asList(ex.varnames()));
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "variables", i, action, tag, "Variables step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 9: couplings (component couplings / nonlocal operators)
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runCouplingsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            String geomTag = asStringOrNull(step.get("geom_tag"));
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("couplings step requires 'tag'");
                CplList clist = !compTag.isEmpty()
                    ? model.component(compTag).cpl()
                    : model.cpl();
                if ("remove".equals(action)) {
                    clist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    Cpl cpl = (Cpl) clist.get(tag);
                    cpl.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", cpl.tag());
                    item.put("active", cpl.isActive());
                    results.add(item);
                } else {
                    Cpl cpl;
                    if (hasTag(clist.tags(), tag)) {
                        cpl = (Cpl) clist.get(tag);
                    } else {
                        if (type.isEmpty()) throw new IllegalArgumentException("couplings create requires 'type'");
                        cpl = (geomTag != null && !geomTag.isEmpty())
                            ? clist.create(tag, type, geomTag)
                            : clist.create(tag, type);
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(cpl.selection(), selSpec, geomTag);
                    applyProperties(cpl, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) cpl.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", cpl.tag());
                    item.put("type", safeStr(cpl.getType()));
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "couplings", i, action, tag, "Coupling operator step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 10: pairs (COMSOL 6.0: elementwise supported; 8 contact props guarded)
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runPairsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "Identity");
            String compTag = asString(step.get("comp_tag"), defaultCompTag);
            String geomTag = asString(step.get("geom_tag"), "geom1");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("pairs step requires 'tag'");
                PairList plist = model.component(compTag).pair();
                if ("remove".equals(action)) {
                    plist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    Pair p = (Pair) plist.get(tag);
                    p.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", p.tag());
                    item.put("active", p.isActive());
                    results.add(item);
                } else if ("swap".equals(action)) {
                    Pair p = (Pair) plist.get(tag);
                    p.swap();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", p.tag());
                    results.add(item);
                } else {
                    Pair p = hasTag(plist.tags(), tag) ? (Pair) plist.get(tag) : plist.create(tag, type, geomTag);
                    Map<String, Object> srcSel = asMapOrNull(step.get("source"));
                    if (srcSel != null) applySelection(p.source(), srcSel, geomTag);
                    Map<String, Object> dstSel = asMapOrNull(step.get("destination"));
                    if (dstSel != null) applySelection(p.destination(), dstSel, geomTag);
                    applyPairProperties(p, asMap(step.get("properties")), "pairs", i, action);
                    if (step.get("active") instanceof Boolean) p.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", p.tag());
                    item.put("type", safeStr(p.type()));
                    item.put("pair_name", safeStr(p.pairName()));
                    results.add(item);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "pairs", i, action, tag, "Pairs step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static boolean isUnsupportedPairProp60(String k) {
        return "extTol".equals(k)
            || "compatibleMeshesTol".equals(k)
            || "contactSearchDist".equals(k)
            || "contactSearchTol".equals(k)
            || "contactSelectionType".equals(k)
            || "manualFrame".equals(k)
            || "excludeSource".equals(k)
            || "excludeDestination".equals(k);
    }

    private static void applyPairProperties(Pair p, Map<String, Object> props, String stage, int stepIdx, String action) {
        if (p == null || props == null || props.isEmpty()) return;
        for (Map.Entry<String, Object> entry : props.entrySet()) {
            String k = entry.getKey();
            Object v = entry.getValue();
            if (v == null) continue;
            if (isUnsupportedPairProp60(k)) {
                throw new WorkflowFailure(
                    "API_UNSUPPORTED",
                    stage,
                    stepIdx,
                    action,
                    p.tag(),
                    "Pair property '" + k + "' is not available in COMSOL 6.0.",
                    null
                );
            }
            if ("label".equals(k)) p.label(String.valueOf(v));
            else if ("active".equals(k) && v instanceof Boolean) p.active(((Boolean) v).booleanValue());
            else if ("pairName".equals(k) || "pair_name".equals(k)) p.pairName(String.valueOf(v));
            else if ("srcFrame".equals(k) || "src_frame".equals(k)) p.srcFrame(String.valueOf(v));
            else if ("dstFrame".equals(k) || "dst_frame".equals(k)) p.dstFrame(String.valueOf(v));
            else if ("searchDist".equals(k)) p.searchDist(String.valueOf(v));
            else if ("searchMethod".equals(k)) p.searchMethod(String.valueOf(v));
            else if ("searchTol".equals(k)) p.searchTol(String.valueOf(v));
            else if ("mapping".equals(k)) p.mapping(String.valueOf(v));
            else if ("elementwise".equals(k)) p.elementwise(String.valueOf(v));
            else if ("manualSelection".equals(k) && v instanceof Boolean) p.manualSelection(((Boolean) v).booleanValue());
            else if ("manualDist".equals(k) && v instanceof Boolean) p.manualDist(((Boolean) v).booleanValue());
        }
    }

    // -----------------------------------------------------------------------
    // Subsystem 11: common
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runCommonStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "");
            String parentTag = asStringOrNull(step.get("parent_tag"));
            String compTag = resolveStepCompTag(step, defaultCompTag);
            String geomTag = asStringOrNull(step.get("geom_tag"));
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("common step requires 'tag'");
                boolean onComp = !compTag.isEmpty();
                CommonList clist = onComp
                    ? model.component(compTag).common()
                    : model.common();
                if ("remove".equals(action)) {
                    if (parentTag != null && !parentTag.isEmpty()) {
                        ((CommonFeature) clist.get(parentTag)).feature().remove(tag);
                    } else {
                        clist.remove(tag);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    CommonFeature cf = (parentTag != null && !parentTag.isEmpty())
                        ? ((CommonFeature) clist.get(parentTag)).feature(tag)
                        : (CommonFeature) clist.get(tag);
                    cf.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", cf.tag());
                    item.put("active", cf.isActive());
                    results.add(item);
                } else if ("feature".equals(action)) {
                    if (parentTag == null || parentTag.isEmpty() || type.isEmpty()) {
                        throw new IllegalArgumentException("common feature requires 'parent_tag' and 'type'");
                    }
                    CommonFeature parent = (CommonFeature) clist.get(parentTag);
                    CommonFeature cf = hasTag(parent.feature().tags(), tag) ? parent.feature(tag) : parent.create(tag, type);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(cf.selection(), selSpec, onComp ? geomTag : null);
                    applyProperties(cf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("parent_tag", parentTag);
                    item.put("tag", cf.tag());
                    item.put("type", safeStr(cf.getType()));
                    results.add(item);
                } else {
                    CommonFeature cf;
                    if (hasTag(clist.tags(), tag)) {
                        cf = (CommonFeature) clist.get(tag);
                    } else {
                        if (type.isEmpty()) throw new IllegalArgumentException("common create requires 'type'");
                        cf = clist.create(tag, type);
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(cf.selection(), selSpec, onComp ? geomTag : null);
                    applyProperties(cf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) cf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", cf.tag());
                    item.put("type", safeStr(cf.getType()));
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "common", i, action, tag, "Common feature step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 12: probes
    // -----------------------------------------------------------------------

    private static String normalizeProbeType(String rawType) {
        if (rawType == null) return "Domain";
        String t = rawType.trim();
        if ("DomainProbe".equalsIgnoreCase(t)) return "Domain";
        if ("BoundaryProbe".equalsIgnoreCase(t)) return "Boundary";
        if ("EdgeProbe".equalsIgnoreCase(t)) return "Edge";
        if ("PointProbe".equalsIgnoreCase(t)) return "Point";
        if ("DomainPointProbe".equalsIgnoreCase(t)) return "DomainPoint";
        if ("GlobalVariableProbe".equalsIgnoreCase(t)) return "GlobalVariable";
        return t;
    }

    private static List<Map<String, Object>> runProbesStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = normalizeProbeType(asString(step.get("type"), "Domain"));
            String compTag = resolveStepCompTag(step, defaultCompTag);
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("probes step requires 'tag'");
                ProbeFeatureList plist = !compTag.isEmpty()
                    ? model.component(compTag).probe()
                    : model.probe();
                if ("remove".equals(action)) {
                    plist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    ProbeFeature pf = (ProbeFeature) plist.get(tag);
                    pf.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", pf.tag());
                    item.put("active", pf.isActive());
                    results.add(item);
                } else if ("gen_result".equals(action)) {
                    ProbeFeature pf = (ProbeFeature) plist.get(tag);
                    String studyTag = asString(step.get("study_tag"), "std1");
                    pf.genResult(studyTag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", pf.tag());
                    item.put("study_tag", studyTag);
                    results.add(item);
                } else {
                    ProbeFeature pf = hasTag(plist.tags(), tag)
                        ? (ProbeFeature) plist.get(tag)
                        : plist.create(tag, type);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(pf.selection(), selSpec, null);
                    applyProperties(pf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) pf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", pf.tag());
                    item.put("type", safeStr(pf.getType()));
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "probes", i, action, tag, "Probe step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 13: views
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runViewsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("views step requires 'tag'");
                ViewList vlist = !compTag.isEmpty()
                    ? model.component(compTag).view()
                    : model.view();
                if ("remove".equals(action)) {
                    vlist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else {
                    View vw;
                    if (hasTag(vlist.tags(), tag)) {
                        vw = (View) vlist.get(tag);
                    } else {
                        Integer dim = asIntOrNull(step.get("dim"));
                        if (dim != null) {
                            vw = vlist.create(tag, dim.intValue());
                        } else {
                            String geomTag = asString(step.get("geom_tag"), "geom1");
                            vw = vlist.create(tag, geomTag);
                        }
                    }
                    applyProperties(vw, asMap(step.get("properties")));
                    Map<String, Object> cam = asMap(step.get("camera"));
                    if (!cam.isEmpty()) applyProperties(vw.camera(), cam);
                    Map<String, Object> ax = asMap(step.get("axis"));
                    if (!ax.isEmpty()) applyProperties(vw.axis(), ax);
                    List<Map<String, Object>> lights = asListOfMaps(step.get("lights"));
                    for (Map<String, Object> ld : lights) {
                        String ltag = asString(ld.get("tag"), "");
                        String ltype = asString(ld.get("type"), "DirectionalLight");
                        if (!ltag.isEmpty()) {
                            ViewFeature lf = hasTag(vw.light().tags(), ltag) ? vw.light(ltag) : vw.light().create(ltag, ltype);
                            applyProperties(lf, asMap(ld.get("properties")));
                        }
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", vw.tag());
                    item.put("sdim", vw.getSDim());
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "views", i, action, tag, "Views step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 14: materials
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runMaterialsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String tag = asString(step.get("tag"), "");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            try {
                MaterialList mlist = !compTag.isEmpty() ? model.component(compTag).material() : model.material();
                if ("create".equals(action) || "modify".equals(action)) {
                    String matType = asString(step.get("material_type"), "Common");
                    Material mat = hasTag(mlist.tags(), tag)
                        ? (Material) mlist.get(tag)
                        : mlist.create(tag, matType);
                    String label = asStringOrNull(step.get("label"));
                    if (label != null && !label.isEmpty()) {
                        mat.label(label);
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) {
                        applySelection(mat.selection(), selSpec, null);
                    }
                    Map<String, Object> props = asMap(step.get("properties"));
                    if (!props.isEmpty()) {
                        String pgroup = asString(step.get("property_group"), "def");
                        applyParamEntityProperties(mat.propertyGroup(pgroup), props);
                    }
                    if (step.get("active") instanceof Boolean) {
                        mat.active(((Boolean) step.get("active")).booleanValue());
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mat.tag());
                    item.put("label", safeStr(mat.label()));
                    results.add(item);
                } else if ("set_properties".equals(action)) {
                    Material mat = (Material) mlist.get(tag);
                    String pgroup = asString(step.get("property_group"), "def");
                    MaterialModel mm = mat.propertyGroup(pgroup);
                    Map<String, Object> props = asMap(step.get("properties"));
                    applyParamEntityProperties(mm, props);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mat.tag());
                    item.put("property_group", pgroup);
                    item.put("properties_set", new ArrayList<>(props.keySet()));
                    results.add(item);
                } else if ("create_property_group".equals(action)) {
                    Material mat = (Material) mlist.get(tag);
                    String pgroup = asString(step.get("property_group"), "CustomGroup");
                    String pgLabel = asString(step.get("property_group_label"), pgroup);
                    MaterialModel mm = hasTag(mat.propertyGroup().tags(), pgroup)
                        ? mat.propertyGroup(pgroup)
                        : mat.propertyGroup().create(pgroup, pgLabel);
                    Map<String, Object> props = asMap(step.get("properties"));
                    applyParamEntityProperties(mm, props);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mat.tag());
                    item.put("property_group", mm.tag());
                    results.add(item);
                } else if ("material_func".equals(action)) {
                    Material mat = (Material) mlist.get(tag);
                    String pgroup = asString(step.get("property_group"), "def");
                    String ftag = asString(step.get("func_tag"), "");
                    String ftype = asString(step.get("func_type"), "Interpolation");
                    if (ftag.isEmpty()) throw new IllegalArgumentException("material_func requires 'func_tag'");
                    MaterialModel mm = mat.propertyGroup(pgroup);
                    FunctionFeature fn = hasTag(mm.func().tags(), ftag) ? mm.func(ftag) : mm.func().create(ftag, ftype);
                    applyProperties(fn, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mat.tag());
                    item.put("property_group", pgroup);
                    item.put("func_tag", fn.tag());
                    results.add(item);
                } else if ("remove".equals(action)) {
                    mlist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    Material mat = (Material) mlist.get(tag);
                    mat.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mat.tag());
                    item.put("active", mat.isActive());
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown materials action: " + action);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "materials", i, action, tag, "Materials step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 15: physics
    // -----------------------------------------------------------------------

    private static Boolean interfaceTagPresent(ModelNode comp, String kind, String tag) {
        try {
            String[] tags = "physics".equals(kind) ? comp.physics().tags() : comp.multiphysics().tags();
            return tags == null ? null : Boolean.valueOf(hasTag(tags, tag));
        } catch (Exception unavailable) {
            return null;
        }
    }

    private static String buildInterfaceFailureFactsJson(
        ModelNode comp,
        String interfaceId,
        String kind,
        String geomTag,
        String tag,
        Boolean tagPreexisting,
        Throwable error
    ) {
        boolean partialTag = Boolean.FALSE.equals(tagPreexisting)
            && Boolean.TRUE.equals(interfaceTagPresent(comp, kind, tag));
        int actualSdim = 0;
        boolean axi = false;
        try {
            if (geomTag != null && !geomTag.isEmpty() && hasTag(comp.geom().tags(), geomTag)) {
                GeomSequence g = comp.geom(geomTag);
                actualSdim = g.getSDim();
                axi = g.isAxisymmetric();
            } else {
                String[] gtags = comp.geom().tags();
                if (gtags != null && gtags.length > 0) {
                    GeomSequence g = comp.geom(gtags[0]);
                    actualSdim = g.getSDim();
                    axi = g.isAxisymmetric();
                }
            }
        } catch (Throwable ignored) {}

        List<String> existingTags = new ArrayList<>();
        List<String> existingIds = new ArrayList<>();
        try {
            String[] ptags = comp.physics().tags();
            if (ptags != null) {
                for (String pt : ptags) {
                    if (partialTag && "physics".equals(kind) && pt.equals(tag)) continue;
                    existingTags.add(pt);
                    try {
                        existingIds.add(safeStr(comp.physics(pt).getType()));
                    } catch (Throwable ignored) {}
                }
            }
        } catch (Throwable ignored) {}

        Map<String, Object> facts = new LinkedHashMap<>();
        facts.put("interface_id", interfaceId);
        facts.put("kind", kind);
        facts.put("geom_tag", geomTag);
        facts.put("actual_sdim", actualSdim);
        facts.put("axisymmetric", axi);
        facts.put("existing_physics_ids", existingIds);
        facts.put("existing_physics_tags", existingTags);
        facts.put("requested_tag", tag);
        if (tagPreexisting != null) facts.put("tag_preexisting", tagPreexisting);
        if (partialTag) facts.put("native_partial_tag", tag);
        facts.put("comsol_error", error.getMessage() != null ? error.getMessage() : error.getClass().getName());
        return toJson(facts);
    }

    private static PhysicsFeature resolvePhysicsFeatureParent(Physics phys, Map<String, Object> step) {
        List<String> fpath = new ArrayList<>();
        String[] arr = toStringArray(step.get("feature_path"));
        if (arr != null) {
            for (String s : arr) {
                if (s != null && !s.isEmpty()) fpath.add(s);
            }
        }
        String parentTag = asStringOrNull(step.get("parent_tag"));
        if (fpath.isEmpty() && parentTag != null && !parentTag.isEmpty()) {
            fpath.add(parentTag);
        }
        if (fpath.isEmpty()) return null;
        PhysicsFeature curr = phys.feature(fpath.get(0));
        for (int j = 1; j < fpath.size(); j++) {
            curr = curr.feature(fpath.get(j));
        }
        return curr;
    }

    private static void applyExtraSelections(
        Object feat,
        Map<String, Object> extraSels,
        String geomTag,
        String stageName,
        int stepIndex,
        String action,
        String tag
    ) {
        if (feat == null || extraSels == null || extraSels.isEmpty()) return;
        for (Map.Entry<String, Object> e : extraSels.entrySet()) {
            String selName = e.getKey();
            Map<String, Object> spec = asMapOrNull(e.getValue());
            if (spec == null) {
                throw new WorkflowFailure(
                    "INVALID_PARAMETER",
                    stageName,
                    stepIndex,
                    action,
                    tag,
                    "Invalid extra_selections specification for slot '" + selName + "'",
                    null
                );
            }
            try {
                Object sel = feat.getClass().getMethod("selection", String.class).invoke(feat, selName);
                applySelection(sel, spec, geomTag);
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                Throwable cause = (t instanceof java.lang.reflect.InvocationTargetException && t.getCause() != null)
                    ? t.getCause()
                    : t;
                throw new WorkflowFailure(
                    "INVALID_PARAMETER",
                    stageName,
                    stepIndex,
                    action,
                    tag,
                    "Failed applying extra selection '" + selName + "': " + cause.getMessage(),
                    cause
                );
            }
        }
    }

    private static List<Map<String, Object>> runPhysicsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String tag = asString(step.get("tag"), "");
            String compTag = asString(step.get("comp_tag"), defaultCompTag);
            try {
                ModelNode comp = model.component(compTag);
                if ("create".equals(action)) {
                    String physicsId = asString(step.get("physics_id"), "");
                    String geomTag = asStringOrNull(step.get("geom_tag"));
                    if (tag.isEmpty() || physicsId.isEmpty()) {
                        throw new IllegalArgumentException("Physics create requires 'tag' and 'physics_id'");
                    }
                    boolean isZeroD = (geomTag == null || geomTag.trim().isEmpty() || comp.geom().tags().length == 0);
                    Physics phys;
                    Boolean tagPreexisting = interfaceTagPresent(comp, "physics", tag);
                    try {
                        phys = isZeroD
                            ? comp.physics().create(tag, physicsId)
                            : comp.physics().create(tag, physicsId, geomTag);
                    } catch (Throwable createErr) {
                        String factsJson = buildInterfaceFailureFactsJson(
                            comp, physicsId, "physics", geomTag, tag, tagPreexisting, createErr);
                        throw new WorkflowFailure(
                            "INVALID_PARAMETER",
                            "physics",
                            i,
                            action,
                            tag,
                            "Failed to create physics interface '" + physicsId + "': " + createErr.getMessage(),
                            createErr,
                            factsJson
                        );
                    }
                    String effectiveGeom = isZeroD ? null : phys.geom();
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) {
                        applySelection(phys.selection(), selSpec, effectiveGeom);
                    }
                    Map<String, Object> topProps = asMap(step.get("properties"));
                    if (!topProps.isEmpty()) {
                        for (String pt : phys.prop().tags()) {
                            PhysicsProp pp = phys.prop(pt);
                            for (Map.Entry<String, Object> pe : topProps.entrySet()) {
                                if (pp.hasProperty(pe.getKey())) {
                                    Map<String, Object> one = new LinkedHashMap<>();
                                    one.put(pe.getKey(), pe.getValue());
                                    applyPhysicsPropProperties(pp, one);
                                }
                            }
                        }
                    }
                    Map<String, Object> propsMap = asMap(step.get("props"));
                    for (Map.Entry<String, Object> pe : propsMap.entrySet()) {
                        Map<String, Object> pvals = asMapOrNull(pe.getValue());
                        if (pvals != null) {
                            applyPhysicsPropProperties(phys.prop(pe.getKey()), pvals);
                        }
                    }
                    Map<String, Object> fieldsMap = asMap(step.get("fields"));
                    for (Map.Entry<String, Object> fe : fieldsMap.entrySet()) {
                        Map<String, Object> fvals = asMapOrNull(fe.getValue());
                        if (fvals != null) {
                            applyPhysicsFieldConfig(phys.field(fe.getKey()), fvals);
                        }
                    }
                    if (step.get("active") instanceof Boolean) {
                        phys.active(((Boolean) step.get("active")).booleanValue());
                    }

                    List<Map<String, Object>> defaultFeatures = new ArrayList<>();
                    for (String ft : phys.feature().tags()) {
                        PhysicsFeature pf = phys.feature(ft);
                        Map<String, Object> finfo = new LinkedHashMap<>();
                        finfo.put("tag", pf.tag());
                        finfo.put("type", safeStr(pf.getType()));
                        finfo.put("label", safeStr(pf.label()));
                        defaultFeatures.add(finfo);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", phys.tag());
                    item.put("physics_id", phys.getType());
                    item.put("geom_tag", effectiveGeom);
                    item.put("default_features", defaultFeatures);
                    results.add(item);
                } else if ("prop".equals(action)) {
                    String physicsTag = asString(step.get("physics_tag"), "");
                    if (physicsTag.isEmpty() || tag.isEmpty()) {
                        throw new IllegalArgumentException("Physics prop requires 'physics_tag' and 'tag'");
                    }
                    Physics phys = comp.physics(physicsTag);
                    PhysicsProp pp = phys.prop(tag);
                    applyPhysicsPropProperties(pp, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("physics_tag", physicsTag);
                    item.put("tag", pp.tag());
                    results.add(item);
                } else if ("field".equals(action)) {
                    String physicsTag = asString(step.get("physics_tag"), "");
                    if (physicsTag.isEmpty() || tag.isEmpty()) {
                        throw new IllegalArgumentException("Physics field requires 'physics_tag' and 'tag'");
                    }
                    Physics phys = comp.physics(physicsTag);
                    PhysicsField pf = phys.field(tag);
                    applyPhysicsFieldConfig(pf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("physics_tag", physicsTag);
                    item.put("tag", pf.tag());
                    item.put("field", safeStr(pf.field()));
                    results.add(item);
                } else if ("feature".equals(action)) {
                    String physicsTag = asString(step.get("physics_tag"), "");
                    String featureType = asString(step.get("feature_type"), asString(step.get("type"), ""));
                    if (physicsTag.isEmpty() || tag.isEmpty() || featureType.isEmpty()) {
                        throw new IllegalArgumentException("Physics feature requires 'physics_tag', 'tag', and 'feature_type'");
                    }
                    Physics phys = comp.physics(physicsTag);
                    PhysicsFeature parent = resolvePhysicsFeatureParent(phys, step);
                    Integer edim = asIntOrNull(step.get("entity_dim"));
                    PhysicsFeature feat;
                    if (parent != null) {
                        feat = hasTag(parent.feature().tags(), tag)
                            ? parent.feature(tag)
                            : ((edim != null) ? parent.create(tag, featureType, edim.intValue()) : parent.create(tag, featureType));
                    } else {
                        feat = hasTag(phys.feature().tags(), tag)
                            ? phys.feature(tag)
                            : ((edim != null) ? phys.create(tag, featureType, edim.intValue()) : phys.create(tag, featureType));
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) {
                        applySelection(feat.selection(), selSpec, phys.geom());
                    }
                    applyExtraSelections(feat, asMap(step.get("extra_selections")), phys.geom(), "physics", i, action, tag);
                    applyParamEntityProperties(feat, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) {
                        feat.active(((Boolean) step.get("active")).booleanValue());
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("physics_tag", physicsTag);
                    item.put("tag", feat.tag());
                    item.put("type", safeStr(feat.getType()));
                    results.add(item);
                } else if ("modify_feature".equals(action)) {
                    String physicsTag = asString(step.get("physics_tag"), "");
                    if (physicsTag.isEmpty() || tag.isEmpty()) {
                        throw new IllegalArgumentException("Physics modify_feature requires 'physics_tag' and 'tag'");
                    }
                    Physics phys = comp.physics(physicsTag);
                    PhysicsFeature parent = resolvePhysicsFeatureParent(phys, step);
                    PhysicsFeature feat;
                    if (parent != null) {
                        if (!hasTag(parent.feature().tags(), tag)) {
                            throw new WorkflowFailure("NODE_NOT_FOUND", "physics", i, action, tag, "Nested physics feature '" + tag + "' not found", null);
                        }
                        feat = parent.feature(tag);
                    } else {
                        if (!hasTag(phys.feature().tags(), tag)) {
                            throw new WorkflowFailure("NODE_NOT_FOUND", "physics", i, action, tag, "Physics feature '" + tag + "' not found in '" + physicsTag + "'", null);
                        }
                        feat = phys.feature(tag);
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) {
                        applySelection(feat.selection(), selSpec, phys.geom());
                    }
                    applyExtraSelections(feat, asMap(step.get("extra_selections")), phys.geom(), "physics", i, action, tag);
                    applyParamEntityProperties(feat, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) {
                        feat.active(((Boolean) step.get("active")).booleanValue());
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("physics_tag", physicsTag);
                    item.put("tag", feat.tag());
                    item.put("type", safeStr(feat.getType()));
                    results.add(item);
                } else if ("remove_feature".equals(action)) {
                    String physicsTag = asString(step.get("physics_tag"), "");
                    if (physicsTag.isEmpty() || tag.isEmpty()) {
                        throw new IllegalArgumentException("Physics remove_feature requires 'physics_tag' and 'tag'");
                    }
                    Physics phys = comp.physics(physicsTag);
                    PhysicsFeature parent = resolvePhysicsFeatureParent(phys, step);
                    if (parent != null) parent.feature().remove(tag);
                    else phys.feature().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("physics_tag", physicsTag);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    String physicsTag = asString(step.get("physics_tag"), "");
                    boolean active = asBoolean(step.get("active"), true);
                    if (!physicsTag.isEmpty()) {
                        Physics phys = comp.physics(physicsTag);
                        PhysicsFeature parent = resolvePhysicsFeatureParent(phys, step);
                        PhysicsFeature feat = (parent != null) ? parent.feature(tag) : phys.feature(tag);
                        feat.active(active);
                    } else {
                        comp.physics(tag).active(active);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    item.put("active", active);
                    results.add(item);
                } else if ("remove".equals(action)) {
                    comp.physics().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("multiphysics".equals(action)) {
                    results.add(execMultiphysicsStep(comp, step, i, "physics"));
                } else {
                    throw new IllegalArgumentException("Unknown physics action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "physics", i, action, tag, "Physics step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static void applyPhysicsFieldConfig(PhysicsField pf, Map<String, Object> cfg) {
        if (pf == null || cfg == null || cfg.isEmpty()) return;
        if (cfg.get("field") != null) pf.field(String.valueOf(cfg.get("field")));
        if (cfg.get("fieldname") != null) {
            String[] fn = toStringArray(cfg.get("fieldname"));
            if (fn != null) pf.fieldname(fn);
        }
        if (cfg.get("component") != null) {
            String[] cp = toStringArray(cfg.get("component"));
            if (cp != null) pf.component(cp);
        }
        if (cfg.get("label") != null) pf.label(String.valueOf(cfg.get("label")));
        if (cfg.get("active") instanceof Boolean) pf.active(((Boolean) cfg.get("active")).booleanValue());
    }

    // -----------------------------------------------------------------------
    // Subsystem 16: multiphysics (no nested feature() in COMSOL 6.0)
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runMultiphysicsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String compTag = asString(step.get("comp_tag"), defaultCompTag);
            try {
                ModelNode comp = model.component(compTag);
                if ("remove".equals(action)) {
                    comp.multiphysics().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("feature".equals(action) || "modify_feature".equals(action) || "remove_feature".equals(action)) {
                    throw new WorkflowFailure(
                        "API_UNSUPPORTED",
                        "multiphysics",
                        i,
                        action,
                        tag,
                        "Nested multiphysics coupling subfeatures (MultiphysicsCoupling.feature()) are not available in COMSOL 6.0.",
                        null
                    );
                } else if ("set_active".equals(action)) {
                    String mpTag = asString(step.get("physics_tag"), asString(step.get("multiphysics_tag"), ""));
                    if (!mpTag.isEmpty()) {
                        throw new WorkflowFailure(
                            "API_UNSUPPORTED",
                            "multiphysics",
                            i,
                            action,
                            tag,
                            "Nested multiphysics coupling subfeatures (MultiphysicsCoupling.feature()) are not available in COMSOL 6.0.",
                            null
                        );
                    }
                    boolean active = asBoolean(step.get("active"), true);
                    comp.multiphysics(tag).active(active);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    item.put("active", active);
                    results.add(item);
                } else if ("modify".equals(action)) {
                    MultiphysicsCoupling mc = comp.multiphysics(tag);
                    String effGeom = asStringOrNull(step.get("geom_tag"));
                    if (effGeom == null || effGeom.isEmpty()) {
                        String[] gtags = comp.geom().tags();
                        effGeom = (gtags != null && gtags.length > 0) ? gtags[0] : null;
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(mc.selection(), selSpec, effGeom);
                    applyExtraSelections(mc, asMap(step.get("extra_selections")), effGeom, "multiphysics", i, action, tag);
                    applyParamEntityProperties(mc, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) mc.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mc.tag());
                    item.put("coupling_id", safeStr(mc.getType()));
                    results.add(item);
                } else {
                    results.add(execMultiphysicsStep(comp, step, i, "multiphysics"));
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "multiphysics", i, action, tag, "Multiphysics step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static Map<String, Object> execMultiphysicsStep(ModelNode comp, Map<String, Object> step, int idx, String stageName) {
        String tag = asString(step.get("tag"), "");
        String couplingId = asString(step.get("coupling_id"), "");
        String geomTag = asStringOrNull(step.get("geom_tag"));
        if (tag.isEmpty() || couplingId.isEmpty()) {
            throw new WorkflowFailure("INVALID_PARAMETER", stageName, idx, "multiphysics", tag, "Multiphysics step requires 'tag' and 'coupling_id'", null);
        }
        List<Map<String, Object>> subFeatures = asListOfMaps(step.get("features"));
        if (!subFeatures.isEmpty()) {
            throw new WorkflowFailure(
                "API_UNSUPPORTED",
                stageName,
                idx,
                "multiphysics",
                tag,
                "Nested multiphysics coupling subfeatures (MultiphysicsCoupling.feature()) are not available in COMSOL 6.0.",
                null
            );
        }
        String effectiveGeom = geomTag;
        if (effectiveGeom == null || effectiveGeom.trim().isEmpty()) {
            String[] gtags = comp.geom().tags();
            effectiveGeom = (gtags != null && gtags.length > 0) ? gtags[0] : "";
        }
        boolean isZeroD = (comp.geom().tags().length == 0 || effectiveGeom.isEmpty());
        MultiphysicsCoupling mc;
        Boolean tagPreexisting = interfaceTagPresent(comp, "multiphysics_coupling", tag);
        try {
            mc = isZeroD
                ? comp.multiphysics().create(tag, couplingId)
                : comp.multiphysics().create(tag, couplingId, effectiveGeom);
        } catch (Throwable createErr) {
            String factsJson = buildInterfaceFailureFactsJson(
                comp, couplingId, "multiphysics_coupling", isZeroD ? null : effectiveGeom, tag, tagPreexisting, createErr);
            throw new WorkflowFailure(
                "INVALID_PARAMETER",
                stageName,
                idx,
                "multiphysics",
                tag,
                "Failed to create multiphysics coupling '" + couplingId + "': " + createErr.getMessage(),
                createErr,
                factsJson
            );
        }
        Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
        if (selSpec != null) {
            applySelection(mc.selection(), selSpec, isZeroD ? null : effectiveGeom);
        }
        applyExtraSelections(mc, asMap(step.get("extra_selections")), isZeroD ? null : effectiveGeom, stageName, idx, "multiphysics", tag);
        applyParamEntityProperties(mc, asMap(step.get("properties")));
        if (step.get("active") instanceof Boolean) {
            mc.active(((Boolean) step.get("active")).booleanValue());
        }
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("action", "multiphysics");
        item.put("tag", mc.tag());
        item.put("coupling_id", safeStr(mc.getType()));
        return item;
    }

    // -----------------------------------------------------------------------
    // Subsystem 17: mesh (lock_mesh guarded with API_UNSUPPORTED in 6.0)
    // -----------------------------------------------------------------------

    private static MeshFeature resolveMeshFeatureParent(MeshSequence mesh, Map<String, Object> step) {
        List<String> fpath = new ArrayList<>();
        String[] arr = toStringArray(step.get("feature_path"));
        if (arr != null) {
            for (String s : arr) {
                if (s != null && !s.isEmpty()) fpath.add(s);
            }
        }
        String parentTag = asStringOrNull(step.get("parent_tag"));
        if (fpath.isEmpty() && parentTag != null && !parentTag.isEmpty()) {
            fpath.add(parentTag);
        }
        if (fpath.isEmpty()) return null;
        MeshFeature curr = mesh.feature(fpath.get(0));
        for (int j = 1; j < fpath.size(); j++) {
            curr = curr.feature(fpath.get(j));
        }
        return curr;
    }

    private static List<Map<String, Object>> runMeshStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String tag = asString(step.get("tag"), "");
            String compTag = asString(step.get("comp_tag"), defaultCompTag);
            try {
                ModelNode comp = model.component(compTag);
                if ("create_sequence".equals(action)) {
                    String geomTag = resolveCompGeomTag(comp, step);
                    String explicitMesh = !tag.isEmpty() ? tag : asStringOrNull(step.get("mesh_tag"));
                    String seqTag;
                    if (explicitMesh != null && !explicitMesh.isEmpty()) {
                        seqTag = explicitMesh;
                    } else if (comp.mesh().tags().length > 0) {
                        seqTag = comp.mesh().tags()[0];
                    } else {
                        seqTag = hasTag(model.mesh().tags(), "mesh1") ? model.mesh().uniquetag("mesh") : "mesh1";
                    }
                    MeshSequence mesh = hasTag(comp.mesh().tags(), seqTag)
                        ? comp.mesh(seqTag)
                        : comp.mesh().create(seqTag, geomTag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mesh.tag());
                    item.put("geom_tag", mesh.geom());
                    results.add(item);
                } else if ("feature".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, null);
                    String type = asString(step.get("type"), "");
                    if (tag.isEmpty() || type.isEmpty()) {
                        throw new IllegalArgumentException("Mesh feature requires 'tag' and 'type'");
                    }
                    MeshSequence mesh = comp.mesh(meshTag);
                    MeshFeature parent = resolveMeshFeatureParent(mesh, step);
                    MeshFeature mf;
                    if (parent != null) {
                        mf = hasTag(parent.feature().tags(), tag) ? parent.feature(tag) : parent.create(tag, type);
                    } else {
                        mf = hasTag(mesh.feature().tags(), tag) ? mesh.feature(tag) : mesh.create(tag, type);
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    Integer edim = asIntOrNull(step.get("entity_dim"));
                    String geomTag = asString(step.get("geom_tag"), mesh.geom());
                    if (selSpec != null) {
                        if (edim != null && !selSpec.containsKey("entity_dim")) {
                            Map<String, Object> mergedSel = new LinkedHashMap<>(selSpec);
                            mergedSel.put("entity_dim", edim);
                            applySelection(mf.selection(), mergedSel, geomTag);
                        } else {
                            applySelection(mf.selection(), selSpec, geomTag);
                        }
                    } else if (edim != null) {
                        mf.selection().geom(geomTag, edim.intValue());
                    }
                    applyProperties(mf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) mf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", meshTag);
                    item.put("tag", mf.tag());
                    item.put("type", safeStr(mf.getType()));
                    results.add(item);
                } else if ("modify_feature".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, null);
                    MeshSequence mesh = comp.mesh(meshTag);
                    MeshFeature parent = resolveMeshFeatureParent(mesh, step);
                    MeshFeature mf = (parent != null) ? parent.feature(tag) : mesh.feature(tag);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(mf.selection(), selSpec, mesh.geom());
                    applyProperties(mf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) mf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", meshTag);
                    item.put("tag", mf.tag());
                    results.add(item);
                } else if ("remove_feature".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, null);
                    MeshSequence mesh = comp.mesh(meshTag);
                    MeshFeature parent = resolveMeshFeatureParent(mesh, step);
                    if (parent != null) parent.feature().remove(tag);
                    else mesh.feature().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", meshTag);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, null);
                    boolean active = asBoolean(step.get("active"), true);
                    MeshSequence mesh = comp.mesh(meshTag);
                    if (tag.isEmpty() || tag.equals(meshTag)) {
                        mesh.active(active);
                    } else {
                        mesh.feature(tag).active(active);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", meshTag);
                    item.put("tag", tag);
                    item.put("active", active);
                    results.add(item);
                } else if ("clear_mesh".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, tag);
                    comp.mesh(meshTag).clearMesh();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", meshTag);
                    results.add(item);
                } else if ("lock_mesh".equals(action)) {
                    throw new WorkflowFailure(
                        "API_UNSUPPORTED",
                        "mesh",
                        i,
                        action,
                        tag,
                        "MeshSequence.lockMesh() is not supported in COMSOL 6.0.",
                        null
                    );
                } else if ("auto_mesh_size".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, tag);
                    Object sz = step.get("auto_mesh_size");
                    if (!(sz instanceof Number)) throw new IllegalArgumentException("auto_mesh_size requires numeric 'auto_mesh_size'");
                    MeshSequence mesh = comp.mesh(meshTag);
                    mesh.automatic(true);
                    mesh.autoMeshSize(((Number) sz).doubleValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", mesh.tag());
                    item.put("auto_mesh_size", Double.valueOf(mesh.autoMeshSize()));
                    results.add(item);
                } else if ("export".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, tag);
                    String outputPath = asString(step.get("output_path"), "");
                    if (outputPath.isEmpty()) throw new IllegalArgumentException("Mesh export requires 'output_path'");
                    comp.mesh(meshTag).export(outputPath);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", meshTag);
                    item.put("output_path", outputPath);
                    results.add(item);
                } else if ("run".equals(action) || "run_feature".equals(action)) {
                    String meshTag = resolveCompMeshTag(comp, step, "run_feature".equals(action) ? null : tag);
                    MeshSequence mesh = comp.mesh(meshTag);
                    if ("run_feature".equals(action)) {
                        String ftag = asString(step.get("feature_tag"), tag);
                        if (ftag.isEmpty()) throw new IllegalArgumentException("run_feature requires 'feature_tag' or 'tag'");
                        mesh.run(ftag);
                    } else {
                        mesh.run();
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("mesh_tag", mesh.tag());
                    item.put("is_complete", mesh.isComplete());
                    item.put("num_elem", mesh.getNumElem());
                    item.put("num_vertex", mesh.getNumVertex());
                    item.put("min_quality", Double.valueOf(safeFinite(mesh.getMinQuality())));
                    item.put("mean_quality", Double.valueOf(safeFinite(mesh.getMeanQuality())));
                    item.put("volume", Double.valueOf(safeFinite(mesh.getVolume())));
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown mesh action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("MODEL_VALIDATION_FAILED", "mesh", i, action, tag, "Mesh step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 18a: study, solver_sequences, batch, solver_events
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runStudyStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String tag = asString(step.get("tag"), asString(step.get("study_tag"), "std1"));
            try {
                if ("create".equals(action)) {
                    Study std = hasTag(model.study().tags(), tag)
                        ? model.study(tag)
                        : model.study().create(tag);
                    boolean genPlots = asBoolean(step.get("gen_plots"), false);
                    std.setGenPlots(genPlots);
                    List<Map<String, Object>> stepDefs = asListOfMaps(step.get("steps"));
                    List<Map<String, Object>> createdSteps = new ArrayList<>();
                    for (Map<String, Object> sdef : stepDefs) {
                        String saction = asString(sdef.get("action"), "create");
                        String stag = asString(sdef.get("tag"), "");
                        String stype = asString(sdef.get("type"), "");
                        if (stag.isEmpty()) {
                            throw new IllegalArgumentException("Study step definition requires 'tag'");
                        }
                        if ("remove".equals(saction)) {
                            std.feature().remove(stag);
                        } else if ("set_active".equals(saction)) {
                            std.feature(stag).active(asBoolean(sdef.get("active"), true));
                        } else {
                            if ("create".equals(saction) && stype.isEmpty() && !hasTag(std.feature().tags(), stag)) {
                                throw new IllegalArgumentException("Study step definition requires 'type'");
                            }
                            StudyFeature sf = hasTag(std.feature().tags(), stag)
                                ? std.feature(stag)
                                : std.create(stag, stype);
                            applyProperties(sf, asMap(sdef.get("properties")));
                            if (sdef.get("active") instanceof Boolean) {
                                sf.active(((Boolean) sdef.get("active")).booleanValue());
                            }
                            Map<String, Object> sinfo = new LinkedHashMap<>();
                            sinfo.put("tag", sf.tag());
                            sinfo.put("type", safeStr(sf.getType()));
                            createdSteps.add(sinfo);
                        }
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", std.tag());
                    item.put("gen_plots", genPlots);
                    item.put("steps", createdSteps);
                    results.add(item);
                } else if ("modify_step".equals(action)) {
                    String studyTag = asString(step.get("study_tag"), tag);
                    Study std = model.study(studyTag);
                    String stepTag = asString(step.get("step_tag"), asString(step.get("feature_tag"), ""));
                    if (stepTag.isEmpty()) throw new IllegalArgumentException("modify_step requires 'step_tag'");
                    StudyFeature sf = std.feature(stepTag);
                    applyProperties(sf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) sf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("study_tag", studyTag);
                    item.put("step_tag", sf.tag());
                    results.add(item);
                } else if ("configure_solver".equals(action)) {
                    String studyTag = asString(step.get("study_tag"), tag);
                    if (!hasTag(model.study().tags(), studyTag)) {
                        throw new WorkflowFailure("NODE_NOT_FOUND", "study", i, action, studyTag, "Study '" + studyTag + "' not found", null);
                    }
                    Study std = model.study(studyTag);
                    String solTag = asStringOrNull(step.get("sol_tag"));
                    String tlist = asStringOrNull(step.get("tlist"));
                    Object rtolObj = step.get("rtol");
                    Object maxstepObj = step.get("maxstep");
                    Map<String, Object> extraProps = asMap(step.get("properties"));

                    if (tlist != null && !tlist.trim().isEmpty()) {
                        for (String ft : std.feature().tags()) {
                            StudyFeature sf = std.feature(ft);
                            if (sf.getType().contains("Time") || sf.hasProperty("tlist")) {
                                sf.set("tlist", tlist.trim());
                            }
                        }
                    }

                    List<SolverSequence> targetSeqs = findStudySolverSequences(model, studyTag);
                    if (targetSeqs.isEmpty()) {
                        String createSolTag = (solTag != null && !solTag.isEmpty()) ? solTag : model.sol().uniquetag("sol1");
                        std.createAutoSequences(createSolTag);
                        targetSeqs = findStudySolverSequences(model, studyTag);
                        if (targetSeqs.isEmpty() && hasTag(model.sol().tags(), createSolTag)) {
                            targetSeqs.add(model.sol(createSolTag));
                        }
                    }

                    List<String> configuredSols = new ArrayList<>();
                    for (SolverSequence sSeq : targetSeqs) {
                        if (solTag != null && !solTag.isEmpty() && !solTag.equals(sSeq.tag()) && targetSeqs.size() > 1) {
                            continue;
                        }
                        configuredSols.add(sSeq.tag());
                        for (String fTag : sSeq.feature().tags()) {
                            SolverFeature sfeat = sSeq.feature(fTag);
                            String ftype = safeStr(sfeat.getType());
                            if (tlist != null && !tlist.trim().isEmpty() && "Time".equalsIgnoreCase(ftype)) {
                                sfeat.set("tlist", tlist.trim());
                            }
                            if (rtolObj != null && sfeat.hasProperty("rtol")) {
                                sfeat.set("rtol", String.valueOf(rtolObj));
                            }
                            if (maxstepObj != null && "Time".equalsIgnoreCase(ftype)) {
                                sfeat.set("maxstepconstraintbdf", "const");
                                sfeat.set("maxstepbdf", String.valueOf(maxstepObj));
                            }
                            if (!extraProps.isEmpty()) {
                                for (Map.Entry<String, Object> pe : extraProps.entrySet()) {
                                    if (sfeat.hasProperty(pe.getKey())) {
                                        setSingleProp(sfeat, pe.getKey(), pe.getValue());
                                    }
                                }
                            }
                        }
                    }

                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("study_tag", studyTag);
                    item.put("sol_tags", configuredSols);
                    results.add(item);
                } else if ("run".equals(action) || "run_no_gen".equals(action)) {
                    String studyTag = asString(step.get("study_tag"), tag);
                    if (!hasTag(model.study().tags(), studyTag)) {
                        throw new WorkflowFailure("NODE_NOT_FOUND", "study", i, action, studyTag, "Study '" + studyTag + "' not found", null);
                    }
                    Study std = model.study(studyTag);
                    long t0 = System.currentTimeMillis();
                    try {
                        if ("run_no_gen".equals(action)) std.runNoGen();
                        else std.run();
                    } catch (Throwable solveErr) {
                        throw new WorkflowFailure("SOLVER_FAILED", "study", i, action, studyTag, "Solver execution failed: " + solveErr.getMessage(), solveErr);
                    }
                    long elapsedMs = System.currentTimeMillis() - t0;

                    String[] allSolTags = model.sol().tags();
                    if (allSolTags.length == 0) {
                        throw new WorkflowFailure("SOLVER_FAILED", "study", i, action, studyTag, "Study run completed without generating any solution", null);
                    }
                    List<SolverSequence> targetSeqs = findStudySolverSequences(model, studyTag);
                    SolverSequence solSeq = targetSeqs.isEmpty() ? model.sol(allSolTags[allSolTags.length - 1]) : targetSeqs.get(0);
                    if (solSeq.isEmpty()) {
                        throw new WorkflowFailure("SOLVER_FAILED", "study", i, action, studyTag, "Solution sequence '" + solSeq.tag() + "' is empty after study run", null);
                    }

                    int numDofs = 0;
                    boolean hasNanOrInf = false;
                    try {
                        double[] uvec = solSeq.getU(1);
                        if (uvec != null) {
                            numDofs = uvec.length;
                            for (double v : uvec) {
                                if (!isFinite(v)) {
                                    hasNanOrInf = true;
                                    break;
                                }
                            }
                        }
                    } catch (Throwable ignored) {}

                    double[] pvals = new double[0];
                    try {
                        double[] pv = solSeq.getPVals();
                        if (pv != null) pvals = pv;
                    } catch (Throwable ignored) {}

                    if (hasNanOrInf) {
                        throw new WorkflowFailure("SOLVER_FAILED", "study", i, action, studyTag, "Solution vector contains NaN or Inf values", null);
                    }

                    Map<String, Object> stats = new LinkedHashMap<>();
                    stats.put("num_dofs", numDofs);
                    stats.put("pvals", pvals);
                    stats.put("has_nan_or_inf", false);

                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("study_tag", studyTag);
                    item.put("sol_tag", solSeq.tag());
                    item.put("elapsed_ms", elapsedMs);
                    item.put("sol_tags", Arrays.asList(allSolTags));
                    item.put("solution_stats", stats);
                    results.add(item);
                } else if ("remove".equals(action)) {
                    model.study().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("clear_solution".equals(action)) {
                    String studyTag = asString(step.get("study_tag"), tag);
                    List<SolverSequence> targetSeqs = findStudySolverSequences(model, studyTag);
                    for (SolverSequence s : targetSeqs) s.clearSolutionData();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("study_tag", studyTag);
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown study action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("SOLVER_FAILED", "study", i, action, tag, "Study step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<SolverSequence> findStudySolverSequences(Model model, String studyTag) {
        List<SolverSequence> matched = new ArrayList<>();
        for (String sTag : model.sol().tags()) {
            SolverSequence s = model.sol(sTag);
            try {
                for (String fTag : s.feature().tags()) {
                    SolverFeature sf = s.feature(fTag);
                    if ("StudyStep".equalsIgnoreCase(sf.getType())) {
                        try {
                            if (studyTag.equals(sf.getString("study"))) {
                                matched.add(s);
                                break;
                            }
                        } catch (Throwable ignored) {}
                    }
                }
            } catch (Throwable ignored) {}
        }
        return matched;
    }

    private static SolverFeature resolveSolverFeaturePath(SolverSequence sol, List<String> path) {
        if (path == null || path.isEmpty()) return null;
        SolverFeature curr = sol.feature(path.get(0));
        for (int i = 1; i < path.size(); i++) {
            curr = curr.feature(path.get(i));
        }
        return curr;
    }

    private static List<Map<String, Object>> runSolverSequencesStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "sol1");
            try {
                if ("create".equals(action)) {
                    String studyTag = asStringOrNull(step.get("study_tag"));
                    SolverSequence sol = hasTag(model.sol().tags(), tag)
                        ? model.sol(tag)
                        : ((studyTag != null && !studyTag.isEmpty()) ? model.sol().create(tag, studyTag) : model.sol().create(tag));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sol.tag());
                    results.add(item);
                } else if ("create_auto_sequence".equals(action)) {
                    String studyTag = asString(step.get("study_tag"), "std1");
                    if (!hasTag(model.study().tags(), studyTag)) {
                        throw new WorkflowFailure("NODE_NOT_FOUND", "solver_sequences", i, action, studyTag, "Study '" + studyTag + "' not found", null);
                    }
                    model.study(studyTag).createAutoSequences(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    item.put("study_tag", studyTag);
                    results.add(item);
                } else if ("feature".equals(action)) {
                    SolverSequence sol = model.sol(tag);
                    String ftag = asString(step.get("feature_tag"), "");
                    String ftype = asString(step.get("feature_type"), "");
                    if (ftag.isEmpty() || ftype.isEmpty()) {
                        throw new IllegalArgumentException("solver_sequences feature requires 'feature_tag' and 'feature_type'");
                    }
                    String[] pathArr = toStringArray(step.get("feature_path"));
                    SolverFeature sf;
                    if (pathArr != null && pathArr.length > 0) {
                        SolverFeature parent = resolveSolverFeaturePath(sol, Arrays.asList(pathArr));
                        sf = hasTag(parent.feature().tags(), ftag) ? parent.feature(ftag) : parent.create(ftag, ftype);
                    } else {
                        sf = hasTag(sol.feature().tags(), ftag) ? sol.feature(ftag) : sol.create(ftag, ftype);
                    }
                    applyProperties(sf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sol.tag());
                    item.put("feature_tag", sf.tag());
                    item.put("feature_type", safeStr(sf.getType()));
                    results.add(item);
                } else if ("modify_feature".equals(action)) {
                    SolverSequence sol = model.sol(tag);
                    String[] pathArr = toStringArray(step.get("feature_path"));
                    String ftag = asStringOrNull(step.get("feature_tag"));
                    List<String> fullPath = new ArrayList<>();
                    if (pathArr != null) {
                        for (String p : pathArr) {
                            if (p != null && !p.isEmpty()) fullPath.add(p);
                        }
                    }
                    if (ftag != null && !ftag.isEmpty() && (fullPath.isEmpty() || !ftag.equals(fullPath.get(fullPath.size() - 1)))) {
                        fullPath.add(ftag);
                    }
                    if (fullPath.isEmpty()) throw new IllegalArgumentException("modify_feature requires 'feature_tag' or 'feature_path'");
                    SolverFeature sf = resolveSolverFeaturePath(sol, fullPath);
                    applyProperties(sf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sol.tag());
                    item.put("feature_tag", sf.tag());
                    results.add(item);
                } else if ("remove_feature".equals(action)) {
                    SolverSequence sol = model.sol(tag);
                    String ftag = asString(step.get("feature_tag"), "");
                    String[] pathArr = toStringArray(step.get("feature_path"));
                    if (pathArr != null && pathArr.length > 0) {
                        SolverFeature parent = resolveSolverFeaturePath(sol, Arrays.asList(pathArr));
                        parent.feature().remove(ftag);
                    } else {
                        sol.feature().remove(ftag);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sol.tag());
                    item.put("feature_tag", ftag);
                    results.add(item);
                } else if ("run".equals(action)) {
                    SolverSequence sol = model.sol(tag);
                    sol.runAll();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sol.tag());
                    item.put("is_empty", sol.isEmpty());
                    results.add(item);
                } else if ("run_from".equals(action)) {
                    SolverSequence sol = model.sol(tag);
                    String fromTag = asString(step.get("from_tag"), "");
                    sol.runFrom(fromTag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", sol.tag());
                    item.put("from_tag", fromTag);
                    results.add(item);
                } else if ("clear_solution_data".equals(action)) {
                    model.sol(tag).clearSolutionData();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("remove".equals(action)) {
                    model.sol().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown solver_sequences action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("SOLVER_FAILED", "solver_sequences", i, action, tag, "Solver sequence step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<Map<String, Object>> runBatchStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("batch step requires 'tag'");
                if ("create".equals(action)) {
                    String type = asString(step.get("type"), "Parametric");
                    BatchFeature bf = model.batch().create(tag, type);
                    String studyTag = asStringOrNull(step.get("study_tag"));
                    if (studyTag != null && !studyTag.isEmpty()) bf.study(studyTag);
                    applyProperties(bf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", bf.tag());
                    item.put("type", safeStr(bf.getType()));
                    results.add(item);
                } else if ("feature".equals(action)) {
                    BatchFeature bf = model.batch(tag);
                    String ftag = asString(step.get("feature_tag"), "");
                    String ftype = asString(step.get("feature_type"), "");
                    if (ftag.isEmpty() || ftype.isEmpty()) throw new IllegalArgumentException("batch feature requires 'feature_tag' and 'feature_type'");
                    BatchFeature cf = hasTag(bf.feature().tags(), ftag) ? bf.feature(ftag) : bf.create(ftag, ftype);
                    applyProperties(cf, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", bf.tag());
                    item.put("feature_tag", cf.tag());
                    results.add(item);
                } else if ("modify".equals(action)) {
                    BatchFeature bf = model.batch(tag);
                    String ftag = asStringOrNull(step.get("feature_tag"));
                    BatchFeature target = (ftag != null && !ftag.isEmpty()) ? bf.feature(ftag) : bf;
                    applyProperties(target, asMap(step.get("properties")));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", target.tag());
                    results.add(item);
                } else if ("attach".equals(action)) {
                    String studyTag = asString(step.get("study_tag"), "std1");
                    model.batch(tag).attach(studyTag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    item.put("study_tag", studyTag);
                    results.add(item);
                } else if ("detach".equals(action)) {
                    model.batch(tag).detach();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("run".equals(action)) {
                    model.batch(tag).run();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("remove".equals(action)) {
                    model.batch().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else {
                    throw new IllegalArgumentException("Unknown batch action: " + action);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("SOLVER_FAILED", "batch", i, action, tag, "Batch step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<Map<String, Object>> runSolverEventsStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "Explicit");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("solver_events step requires 'tag'");
                if ("remove".equals(action)) {
                    model.solverEvent().remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    Event ev = model.solverEvent(tag);
                    ev.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", ev.tag());
                    item.put("active", ev.isActive());
                    results.add(item);
                } else {
                    Event ev = hasTag(model.solverEvent().tags(), tag)
                        ? model.solverEvent(tag)
                        : model.solverEvent().create(tag, type);
                    if (step.get("condition") != null) ev.condition(String.valueOf(step.get("condition")));
                    if (step.get("period") != null) ev.period(String.valueOf(step.get("period")));
                    if (step.get("start") != null) ev.start(String.valueOf(step.get("start")));
                    if (step.get("active") instanceof Boolean) ev.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", ev.tag());
                    results.add(item);
                }
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "solver_events", i, action, tag, "Solver event step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Extended Subsystems: extra_dims, mass_properties, reduced_models, low_level_fem
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runExtraDimsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "AttachDimensions");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("extra_dims step requires 'tag'");
                ExtraDimList xlist = !compTag.isEmpty()
                    ? model.component(compTag).extraDim()
                    : model.extraDim();
                if ("remove".equals(action)) {
                    xlist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    ExtraDimFeature xf = (ExtraDimFeature) xlist.get(tag);
                    xf.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", xf.tag());
                    item.put("active", xf.isActive());
                    results.add(item);
                } else {
                    ExtraDimFeature xf = hasTag(xlist.tags(), tag)
                        ? (ExtraDimFeature) xlist.get(tag)
                        : xlist.create(tag, type);
                    String xdTag = asStringOrNull(step.get("extradim_tag"));
                    if (xdTag != null && !xdTag.isEmpty() && xf.hasProperty("extradim")) {
                        xf.set("extradim", xdTag);
                    }
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) {
                        String selProp = asString(step.get("selection_property"), "");
                        if (!selProp.isEmpty()) {
                            applySelection(xf.selection(selProp), selSpec, null);
                        } else {
                            applySelection(xf.selection(), selSpec, null);
                        }
                    }
                    applyProperties(xf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) xf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", xf.tag());
                    item.put("type", safeStr(xf.getType()));
                    results.add(item);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "extra_dims", i, action, tag, "ExtraDim step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<Map<String, Object>> runMassPropertiesStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "MassProperties");
            String compTag = resolveStepCompTag(step, defaultCompTag);
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("mass_properties step requires 'tag'");
                ProbeFeatureList mlist = !compTag.isEmpty()
                    ? model.component(compTag).massProp()
                    : model.massProp();
                if ("remove".equals(action)) {
                    mlist.remove(tag);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    ProbeFeature mp = (ProbeFeature) mlist.get(tag);
                    mp.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mp.tag());
                    item.put("active", mp.isActive());
                    results.add(item);
                } else {
                    ProbeFeature mp = hasTag(mlist.tags(), tag)
                        ? (ProbeFeature) mlist.get(tag)
                        : mlist.create(tag, type);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) applySelection(mp.selection(), selSpec, null);
                    applyProperties(mp, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) mp.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", mp.tag());
                    item.put("type", safeStr(mp.getType()));
                    results.add(item);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "mass_properties", i, action, tag, "MassProperties step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<Map<String, Object>> runThermodynamicsStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "PropertyPackage");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("thermodynamics step requires 'tag'");
                if ("remove".equals(action)) {
                    String[] fpath = toStringArray(step.get("feature_path"));
                    if (fpath != null && fpath.length > 0) {
                        ThermodynamicsFeature cur = model.thermodynamics().feature(tag);
                        for (int p = 0; p < fpath.length - 1; p++) {
                            cur = cur.feature(fpath[p]);
                        }
                        cur.feature().remove(fpath[fpath.length - 1]);
                    } else {
                        model.thermodynamics().feature().remove(tag);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("set_active".equals(action)) {
                    ThermodynamicsFeature tf = resolveThermoFeature(model, tag, toStringArray(step.get("feature_path")));
                    tf.active(asBoolean(step.get("active"), true));
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tf.tag());
                    item.put("active", tf.isActive());
                    results.add(item);
                } else if ("store_persistence".equals(action)) {
                    ThermodynamicsFeature tf = resolveThermoFeature(model, tag, toStringArray(step.get("feature_path")));
                    tf.storePersistenceData();
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tf.tag());
                    results.add(item);
                } else if ("feature".equals(action)) {
                    ThermodynamicsFeature parent = resolveThermoFeature(model, tag, toStringArray(step.get("feature_path")));
                    String ftag = asString(step.get("feature_tag"), "");
                    String ftype = asString(step.get("feature_type"), "");
                    if (ftag.isEmpty() || ftype.isEmpty()) {
                        throw new IllegalArgumentException("thermodynamics feature requires 'feature_tag' and 'feature_type'");
                    }
                    ThermodynamicsFeature child = hasTag(parent.feature().tags(), ftag)
                        ? parent.feature(ftag)
                        : parent.create(ftag, ftype);
                    applyProperties(child, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) child.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tag);
                    item.put("feature_tag", child.tag());
                    item.put("type", safeStr(child.getType()));
                    results.add(item);
                } else {
                    ThermodynamicsFeature tf = hasTag(model.thermodynamics().feature().tags(), tag)
                        ? model.thermodynamics().feature(tag)
                        : model.thermodynamics().create(tag, type);
                    applyProperties(tf, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) tf.active(((Boolean) step.get("active")).booleanValue());
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", tf.tag());
                    item.put("type", safeStr(tf.getType()));
                    results.add(item);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "thermodynamics", i, action, tag, "Thermodynamics step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static ThermodynamicsFeature resolveThermoFeature(Model model, String tag, String[] fpath) {
        ThermodynamicsFeature cur = model.thermodynamics().feature(tag);
        if (fpath != null) {
            for (String seg : fpath) {
                if (seg != null && !seg.isEmpty()) cur = cur.feature(seg);
            }
        }
        return cur;
    }

    private static List<Map<String, Object>> runReducedModelsStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "AWE");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("reduced_models step requires 'tag'");
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("action", action);
                item.put("tag", tag);
                if ("remove".equals(action)) {
                    model.reduced().remove(tag);
                } else if ("set_active".equals(action)) {
                    ReducedModel rm = model.reduced(tag);
                    rm.active(asBoolean(step.get("active"), true));
                    item.put("active", rm.isActive());
                } else if ("export".equals(action)) {
                    String outPath = asString(step.get("output_path"), "");
                    if (outPath.isEmpty()) throw new IllegalArgumentException("reduced_models export requires 'output_path'");
                    model.reduced().exportReducedModel(tag, outPath);
                    item.put("output_path", outPath);
                } else if ("import".equals(action)) {
                    String inPath = asString(step.get("file_path"), "");
                    if (inPath.isEmpty()) throw new IllegalArgumentException("reduced_models import requires 'file_path'");
                    ReducedModel rm = model.reduced().importReducedModel(tag, inPath);
                    item.put("type", safeStr(rm.getType()));
                } else if ("set_parameter".equals(action)) {
                    ReducedModel rm = model.reduced(tag);
                    String pname = asString(step.get("name"), "");
                    String expr = asString(step.get("expr"), "");
                    rm.setParameter(pname, expr);
                    item.put("name", pname);
                    item.put("expr", expr);
                } else if ("set_control".equals(action)) {
                    ReducedModel rm = model.reduced(tag);
                    String cname = asString(step.get("name"), "");
                    String expr = asString(step.get("expr"), "");
                    rm.setControl(cname, expr);
                    item.put("name", cname);
                    item.put("expr", expr);
                } else if ("rename_control".equals(action)) {
                    ReducedModel rm = model.reduced(tag);
                    String cname = asString(step.get("name"), "");
                    String newName = asString(step.get("new_name"), "");
                    rm.renameControl(cname, newName);
                    item.put("name", cname);
                    item.put("new_name", newName);
                } else if ("rename_output".equals(action)) {
                    ReducedModel rm = model.reduced(tag);
                    String oname = asString(step.get("name"), "");
                    String newName = asString(step.get("new_name"), "");
                    rm.renameOutput(oname, newName);
                    item.put("name", oname);
                    item.put("new_name", newName);
                } else if ("inspect_matrices".equals(action)) {
                    ReducedModel rm = model.reduced(tag);
                    item.put("controls", Arrays.asList(rm.getControls()));
                    item.put("outputs", Arrays.asList(rm.getOutputs()));
                    item.put("parameters", Arrays.asList(rm.getParameters()));
                    item.put("matrices", Arrays.asList(rm.getMatrices()));
                    item.put("vectors", Arrays.asList(rm.getVectors()));
                } else {
                    ReducedModel rm = hasTag(model.reduced().tags(), tag)
                        ? model.reduced(tag)
                        : model.reduced().create(tag, type);
                    applyProperties(rm, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) rm.active(((Boolean) step.get("active")).booleanValue());
                    item.put("type", safeStr(rm.getType()));
                }
                results.add(item);
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "reduced_models", i, action, tag, "ReducedModel step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<Map<String, Object>> runExternalInterfacesStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String tag = asString(step.get("tag"), "");
            String type = asString(step.get("type"), "SimulinkCosimulation");
            try {
                if (tag.isEmpty()) throw new IllegalArgumentException("external_interfaces step requires 'tag'");
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("action", action);
                item.put("tag", tag);
                if ("remove".equals(action)) {
                    model.externalInterface().remove(tag);
                } else if ("set_active".equals(action)) {
                    ExternalInterfaceFeature ef = model.externalInterface(tag);
                    ef.active(asBoolean(step.get("active"), true));
                    item.put("active", ef.isActive());
                } else if ("run".equals(action)) {
                    model.externalInterface(tag).run();
                } else if ("import_image".equals(action)) {
                    model.externalInterface(tag).importImage();
                } else if ("discard_image".equals(action)) {
                    model.externalInterface(tag).discardImage();
                } else {
                    ExternalInterfaceFeature ef = hasTag(model.externalInterface().tags(), tag)
                        ? model.externalInterface(tag)
                        : model.externalInterface().create(tag, type);
                    applyProperties(ef, asMap(step.get("properties")));
                    if (step.get("active") instanceof Boolean) ef.active(((Boolean) step.get("active")).booleanValue());
                    item.put("type", safeStr(ef.getType()));
                }
                results.add(item);
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "external_interfaces", i, action, tag, "ExternalInterface step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static List<Map<String, Object>> runLowLevelFemStage(Model model, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "create");
            String kind = asString(step.get("kind"), "");
            String tag = asString(step.get("tag"), "");
            String refTag = asString(step.get("ref_tag"), "");
            String ftype = asString(step.get("type"), "");
            String subColl = asString(step.get("sub_collection"), "objective");
            Map<String, Object> props = asMap(step.get("properties"));
            Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
            try {
                if (kind.isEmpty() || tag.isEmpty()) {
                    throw new IllegalArgumentException("low_level_fem step requires 'kind' and 'tag'");
                }
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("action", action);
                item.put("kind", kind);
                item.put("tag", tag);

                if ("frame".equals(kind)) {
                    if ("remove".equals(action)) model.frame().remove(tag);
                    else if ("set_active".equals(action)) model.frame(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Frame fr = hasTag(model.frame().tags(), tag)
                            ? model.frame(tag)
                            : model.frame().create(tag, refTag.isEmpty() ? "geom1" : refTag);
                        String[] coord = toStringArray(props.get("coord"));
                        if (coord != null) fr.coord(coord);
                        if (props.get("geom") != null) fr.geom(String.valueOf(props.get("geom")));
                        if (step.get("active") instanceof Boolean) fr.active(((Boolean) step.get("active")).booleanValue());
                        item.put("coord", Arrays.asList(fr.coord()));
                    }
                } else if ("shape".equals(kind)) {
                    if ("remove".equals(action)) model.shape().remove(tag);
                    else if ("set_active".equals(action)) model.shape(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Shape sh = hasTag(model.shape().tags(), tag)
                            ? model.shape(tag)
                            : model.shape().create(tag, refTag.isEmpty() ? "fr1" : refTag);
                        if (selSpec != null) applySelection(sh.selection(), selSpec, null);
                        if ("feature".equals(action)) {
                            String ctag = asString(step.get("feature_tag"), "");
                            String ctype = asString(step.get("feature_type"), ftype);
                            sh.create(ctag, ctype);
                            item.put("feature_tag", ctag);
                        }
                        if (props.get("frame") != null) sh.frame(String.valueOf(props.get("frame")));
                        if (props.get("elementSet") != null) sh.elementSet(String.valueOf(props.get("elementSet")));
                        if (step.get("active") instanceof Boolean) sh.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("field".equals(kind)) {
                    if ("remove".equals(action)) model.field().remove(tag);
                    else if ("set_active".equals(action)) model.field(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Field fd = hasTag(model.field().tags(), tag)
                            ? model.field(tag)
                            : model.field().create(tag, refTag.isEmpty() ? "geom1" : refTag);
                        if (props.get("field") != null) fd.field(String.valueOf(props.get("field")));
                        if (props.get("fieldname") != null) fd.fieldname(String.valueOf(props.get("fieldname")));
                        if (props.get("type") != null) fd.type(String.valueOf(props.get("type")));
                        String[] shp = toStringArray(props.get("shape"));
                        if (shp != null) fd.shape(shp);
                        if (step.get("active") instanceof Boolean) fd.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("weak".equals(kind)) {
                    if ("remove".equals(action)) model.weak().remove(tag);
                    else if ("set_active".equals(action)) model.weak(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Weak wk = hasTag(model.weak().tags(), tag)
                            ? model.weak(tag)
                            : (Weak) model.weak().create(tag);
                        if (props.get("weak") instanceof List) wk.weak(toStringArray(props.get("weak")));
                        else if (props.get("weak") instanceof String) wk.weak((String) props.get("weak"));
                        if (props.get("condition") != null) wk.condition(String.valueOf(props.get("condition")));
                        if (props.get("intRule") instanceof List) wk.intRule(toStringArray(props.get("intRule")));
                        else if (props.get("intRule") instanceof String) wk.intRule((String) props.get("intRule"));
                        if (selSpec != null) applySelection(wk.selection(), selSpec, null);
                        if (step.get("active") instanceof Boolean) wk.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("constr".equals(kind)) {
                    if ("remove".equals(action)) model.constr().remove(tag);
                    else if ("set_active".equals(action)) model.constr(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Constr cn;
                        if (hasTag(model.constr().tags(), tag)) {
                            cn = model.constr(tag);
                        } else {
                            String[] shapes = toStringArray(props.get("shape"));
                            if (shapes != null && shapes.length > 0) {
                                cn = model.constr().create(tag, shapes);
                            } else {
                                int gflag = asInt(props.get("global"), 1);
                                cn = model.constr().create(tag, gflag);
                            }
                        }
                        if ("feature".equals(action)) {
                            String ctag = asString(step.get("feature_tag"), "");
                            cn.create(ctag);
                            item.put("feature_tag", ctag);
                        }
                        if (step.get("active") instanceof Boolean) cn.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("ode".equals(kind)) {
                    if ("remove".equals(action)) model.ode().remove(tag);
                    else if ("set_active".equals(action)) model.ode(tag).active(asBoolean(step.get("active"), true));
                    else {
                        if (props.get("field") != null) {
                            throw new WorkflowFailure(
                                "API_UNSUPPORTED",
                                "low_level_fem",
                                i,
                                action,
                                tag,
                                "Ode.field() is not available in COMSOL 6.0.",
                                null
                            );
                        }
                        Ode od = hasTag(model.ode().tags(), tag)
                            ? model.ode(tag)
                            : model.ode().create(tag);
                        if (props.get("type") != null) od.type(String.valueOf(props.get("type")));
                        if (props.get("valueType") != null) od.valueType(String.valueOf(props.get("valueType")));
                        String[] state = toStringArray(props.get("state"));
                        if (state != null) od.state(state);
                        String[] warr = toStringArray(props.get("weak"));
                        if (warr != null) od.weak(warr);
                        Map<String, Object> eqs = asMapOrNull(props.get("ode"));
                        if (eqs != null) {
                            for (Map.Entry<String, Object> e : eqs.entrySet()) {
                                od.ode(e.getKey(), String.valueOf(e.getValue()));
                            }
                        }
                        if (step.get("active") instanceof Boolean) od.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("init".equals(kind)) {
                    if ("remove".equals(action)) model.init().remove(tag);
                    else if ("set_active".equals(action)) model.init(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Init inNode = hasTag(model.init().tags(), tag)
                            ? model.init(tag)
                            : (Init) model.init().create(tag);
                        if (selSpec != null) applySelection(inNode.selection(), selSpec, null);
                        for (Map.Entry<String, Object> e : props.entrySet()) {
                            inNode.set(e.getKey(), String.valueOf(e.getValue()));
                        }
                        if (step.get("active") instanceof Boolean) inNode.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("coeff".equals(kind)) {
                    if ("remove".equals(action)) model.coeff().remove(tag);
                    else if ("set_active".equals(action)) model.coeff(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Coeff cf = hasTag(model.coeff().tags(), tag)
                            ? model.coeff(tag)
                            : model.coeff().create(tag, refTag.isEmpty() ? "fd1" : refTag);
                        String[] flds = toStringArray(props.get("field"));
                        if (flds != null) cf.field(flds);
                        String[] irs = toStringArray(props.get("intRule"));
                        if (irs != null) cf.intRule(irs);
                        if ("feature".equals(action)) {
                            String ctag = asString(step.get("feature_tag"), "");
                            cf.create(ctag);
                            item.put("feature_tag", ctag);
                        }
                        if (step.get("active") instanceof Boolean) cf.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("intRule".equals(kind)) {
                    if ("remove".equals(action)) model.intRule().remove(tag);
                    else if ("set_active".equals(action)) model.intRule(tag).active(asBoolean(step.get("active"), true));
                    else {
                        IntRule ir = hasTag(model.intRule().tags(), tag)
                            ? model.intRule(tag)
                            : model.intRule().create(tag, refTag.isEmpty() ? "fr1" : refTag);
                        if (props.get("frame") != null) ir.frame(String.valueOf(props.get("frame")));
                        if ("feature".equals(action)) {
                            String ctag = asString(step.get("feature_tag"), "");
                            ir.create(ctag);
                            item.put("feature_tag", ctag);
                        }
                        if (step.get("active") instanceof Boolean) ir.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("elem".equals(kind)) {
                    if ("remove".equals(action)) model.elem().remove(tag);
                    else if ("set_active".equals(action)) model.elem(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Element el = hasTag(model.elem().tags(), tag)
                            ? model.elem(tag)
                            : model.elem().create(tag, refTag.isEmpty() ? "geom1" : refTag);
                        if (step.get("active") instanceof Boolean) el.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("elementSet".equals(kind)) {
                    if ("remove".equals(action)) model.elementSet().remove(tag);
                    else if ("set_active".equals(action)) model.elementSet(tag).active(asBoolean(step.get("active"), true));
                    else {
                        ElementSet es = hasTag(model.elementSet().tags(), tag)
                            ? model.elementSet(tag)
                            : (ElementSet) model.elementSet().create(tag);
                        for (Map.Entry<String, Object> e : props.entrySet()) {
                            es.set(e.getKey(), String.valueOf(e.getValue()));
                        }
                        if (step.get("active") instanceof Boolean) es.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("bem".equals(kind)) {
                    if ("remove".equals(action)) model.bem().remove(tag);
                    else if ("set_active".equals(action)) model.bem(tag).active(asBoolean(step.get("active"), true));
                    else {
                        BEMFeature bf = hasTag(model.bem().tags(), tag)
                            ? model.bem(tag)
                            : model.bem().create(tag, ftype);
                        applyProperties(bf, props);
                        if (selSpec != null) applySelection(bf.selection(), selSpec, null);
                        if (step.get("active") instanceof Boolean) bf.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("group".equals(kind)) {
                    if ("remove".equals(action)) model.group().remove(tag);
                    else if ("set_active".equals(action)) model.group(tag).active(asBoolean(step.get("active"), true));
                    else {
                        Group gp = hasTag(model.group().tags(), tag)
                            ? model.group(tag)
                            : model.group().create(tag, ftype);
                        if (props.get("identifier") != null) gp.identifier(String.valueOf(props.get("identifier")));
                        if (props.get("paramName") != null) gp.paramName(String.valueOf(props.get("paramName")));
                        if (step.get("active") instanceof Boolean) gp.active(((Boolean) step.get("active")).booleanValue());
                    }
                } else if ("opt".equals(kind)) {
                    if ("constr".equals(subColl)) {
                        if ("remove".equals(action)) model.opt().constr().remove(tag);
                        else {
                            Constr cn = hasTag(model.opt().constr().tags(), tag)
                                ? model.opt().constr(tag)
                                : model.opt().constr().create(tag, asInt(props.get("global"), 1));
                            if (step.get("active") instanceof Boolean) cn.active(((Boolean) step.get("active")).booleanValue());
                        }
                    } else {
                        OptFeatureList olist;
                        if ("bound".equals(subColl)) olist = model.opt().bound();
                        else if ("gconstr".equals(subColl)) olist = model.opt().gconstr();
                        else if ("scale".equals(subColl)) olist = model.opt().scale();
                        else olist = model.opt().objective();
                        if ("remove".equals(action)) olist.remove(tag);
                        else if ("set_active".equals(action)) olist.get(tag).active(asBoolean(step.get("active"), true));
                        else {
                            OptFeature of = hasTag(olist.tags(), tag) ? olist.get(tag) : olist.create(tag);
                            if (props.get("comp") != null) of.comp(String.valueOf(props.get("comp")));
                            if (props.get("field") != null) of.field(String.valueOf(props.get("field")));
                            if (props.get("lbound") != null) of.lbound(String.valueOf(props.get("lbound")));
                            if (props.get("ubound") != null) of.ubound(String.valueOf(props.get("ubound")));
                            if (props.get("scale") != null) of.scale(String.valueOf(props.get("scale")));
                            if (props.get("constr") != null) of.constr(String.valueOf(props.get("constr")));
                            applyProperties(of, props);
                            if (step.get("active") instanceof Boolean) of.active(((Boolean) step.get("active")).booleanValue());
                        }
                    }
                    item.put("sub_collection", subColl);
                } else {
                    throw new IllegalArgumentException("Unknown low_level_fem kind: " + kind);
                }
                results.add(item);
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "low_level_fem", i, action, tag, "Low-level FEM step (" + kind + ") failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    // -----------------------------------------------------------------------
    // Subsystem 18b: postprocess & node_ops
    // -----------------------------------------------------------------------

    private static List<Map<String, Object>> runPostprocessStage(
        Model model,
        String defaultCompTag,
        List<Map<String, Object>> ops,
        Map<String, Object> numericalResults,
        List<String> exportedFiles
    ) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String subAction = asString(step.get("sub_action"), "");
            String tag = asString(step.get("tag"), "");
            try {
                if ("dataset".equals(action)) {
                    String type = asString(step.get("type"), "Solution");
                    if (tag.isEmpty()) throw new IllegalArgumentException("Dataset step requires 'tag'");
                    if ("remove".equals(subAction)) {
                        model.result().dataset().remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", subAction);
                        item.put("tag", tag);
                        results.add(item);
                    } else {
                        DatasetFeature ds = hasTag(model.result().dataset().tags(), tag)
                            ? model.result().dataset(tag)
                            : model.result().dataset().create(tag, type);
                        applyProperties(ds, asMap(step.get("properties")));
                        Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                        if (selSpec != null) {
                            applySelection(ds.selection(), selSpec, null);
                        }
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("tag", ds.tag());
                        item.put("type", safeStr(ds.getType()));
                        results.add(item);
                    }
                } else if ("numerical".equals(action)) {
                    String type = asString(step.get("type"), "EvalGlobal");
                    String datasetTag = asString(step.get("dataset_tag"), "dset1");
                    String[] exprs = toStringArray(step.get("expressions"));
                    if (tag.isEmpty()) tag = model.result().numerical().uniquetag("num1");
                    if (exprs == null || exprs.length == 0) {
                        throw new IllegalArgumentException("Numerical evaluation requires non-empty 'expressions'");
                    }
                    NumericalFeature nf = hasTag(model.result().numerical().tags(), tag)
                        ? model.result().numerical(tag)
                        : model.result().numerical().create(tag, type);
                    nf.set("data", datasetTag);
                    Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                    if (selSpec != null) {
                        applySelection(nf.selection(), selSpec, null);
                    }
                    nf.set("expr", exprs);
                    applyProperties(nf, asMap(step.get("properties")));
                    Map<String, Object> evalOut = readNumericalFeature(nf, datasetTag, exprs);
                    numericalResults.put(nf.tag(), evalOut);
                    Map<String, Object> item = new LinkedHashMap<>(evalOut);
                    item.put("action", action);
                    results.add(item);
                } else if ("table".equals(action)) {
                    String tAct = subAction.isEmpty() ? asString(step.get("table_action"), "create") : subAction;
                    if (tag.isEmpty()) tag = model.result().table().uniquetag("tbl1");
                    if ("remove".equals(tAct)) {
                        model.result().table().remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", tAct);
                        item.put("tag", tag);
                        results.add(item);
                    } else {
                        TableFeature tf = hasTag(model.result().table().tags(), tag)
                            ? model.result().table(tag)
                            : model.result().table().create(tag, "Table");
                        applyProperties(tf, asMap(step.get("properties")));
                        String[] headers = toStringArray(step.get("headers"));
                        if (headers != null && headers.length > 0) {
                            tf.setColumnHeaders(headers);
                        }
                        if (step.get("rows") instanceof List) {
                            List<?> rawRows = (List<?>) step.get("rows");
                            if (!rawRows.isEmpty()) {
                                double[][] rowsArr = new double[rawRows.size()][];
                                for (int r = 0; r < rawRows.size(); r++) rowsArr[r] = toDoubleArray(rawRows.get(r));
                                tf.addRows(rowsArr);
                            }
                        }
                        if ("clear".equals(tAct)) tf.clearTableData();
                        if ("save".equals(tAct)) {
                            String outPath = asString(step.get("output_path"), "");
                            if (outPath.isEmpty()) throw new IllegalArgumentException("table save requires 'output_path'");
                            tf.save(outPath);
                            exportedFiles.add(outPath);
                        }
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", tAct);
                        item.put("tag", tf.tag());
                        item.put("n_rows", tf.getNRows());
                        try { item.put("headers", Arrays.asList(tf.getColumnHeaders())); } catch (Throwable ignored) {}
                        if ("get_data".equals(tAct)) {
                            try { item.put("real", tf.getReal()); } catch (Throwable ignored) {}
                            try { item.put("table_data", tf.getTableData(true)); } catch (Throwable ignored) {}
                        }
                        results.add(item);
                    }
                } else if ("evaluation_group".equals(action)) {
                    String egAct = subAction.isEmpty() ? "create" : subAction;
                    if (tag.isEmpty()) tag = model.result().evaluationGroup().uniquetag("eg1");
                    if ("remove".equals(egAct)) {
                        model.result().evaluationGroup().remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", egAct);
                        item.put("tag", tag);
                        results.add(item);
                    } else {
                        EvaluationGroupFeature eg = hasTag(model.result().evaluationGroup().tags(), tag)
                            ? model.result().evaluationGroup(tag)
                            : model.result().evaluationGroup().create(tag, "EvaluationGroup");
                        applyProperties(eg, asMap(step.get("properties")));
                        String ftag = asStringOrNull(step.get("feature_tag"));
                        String ftype = asStringOrNull(step.get("feature_type"));
                        if ("add_feature".equals(egAct) || (ftag != null && !ftag.isEmpty() && ftype != null && !ftype.isEmpty())) {
                            if (ftag == null || ftag.isEmpty() || ftype == null || ftype.isEmpty()) {
                                throw new IllegalArgumentException("evaluation_group add_feature requires 'feature_tag' and 'feature_type'");
                            }
                            EvaluationFeature ef = hasTag(eg.feature().tags(), ftag) ? eg.feature(ftag) : eg.create(ftag, ftype);
                            String dset = asStringOrNull(step.get("dataset_tag"));
                            if (dset != null && !dset.isEmpty() && ef.hasProperty("data")) ef.set("data", dset);
                            String[] exprs = toStringArray(step.get("expressions"));
                            if (exprs != null && exprs.length > 0 && ef.hasProperty("expr")) ef.set("expr", exprs);
                            Map<String, Object> selSpec = asMapOrNull(step.get("selection"));
                            if (selSpec != null) applySelection(ef.selection(), selSpec, null);
                            applyProperties(ef, asMap(step.get("properties")));
                        }
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", egAct);
                        item.put("tag", eg.tag());
                        if ("run".equals(egAct)) {
                            eg.run();
                            item.put("n_rows", eg.getNRows());
                            try { item.put("headers", Arrays.asList(eg.getColumnHeaders())); } catch (Throwable ignored) {}
                            try { item.put("real", eg.getReal()); } catch (Throwable ignored) {}
                            try { item.put("table_data", eg.getTableData(true)); } catch (Throwable ignored) {}
                        }
                        results.add(item);
                    }
                } else if ("plot_group".equals(action)) {
                    String type = asString(step.get("type"), "PlotGroup2D");
                    String datasetTag = asStringOrNull(step.get("dataset_tag"));
                    if (tag.isEmpty()) tag = model.result().uniquetag("pg1");
                    if ("remove".equals(subAction)) {
                        model.result().remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", subAction);
                        item.put("tag", tag);
                        results.add(item);
                    } else {
                        ResultFeature pg = hasTag(model.result().tags(), tag)
                            ? model.result(tag)
                            : model.result().create(tag, type);
                        if (datasetTag != null && !datasetTag.isEmpty() && pg.hasProperty("data")) {
                            pg.set("data", datasetTag);
                        }
                        applyProperties(pg, asMap(step.get("properties")));
                        List<Map<String, Object>> childPlots = asListOfMaps(step.get("plots"));
                        List<Map<String, Object>> plotSummaries = new ArrayList<>();
                        for (Map<String, Object> pdef : childPlots) {
                            String ptag = asString(pdef.get("tag"), "");
                            String ptype = asString(pdef.get("type"), "");
                            if (ptag.isEmpty() || ptype.isEmpty()) {
                                throw new IllegalArgumentException("Plot feature requires 'tag' and 'type'");
                            }
                            ResultFeature pf = hasTag(pg.feature().tags(), ptag)
                                ? pg.feature(ptag)
                                : pg.feature().create(ptag, ptype);
                            Map<String, Object> psel = asMapOrNull(pdef.get("selection"));
                            if (psel != null) {
                                applySelection(pf.selection(), psel, null);
                            }
                            applyProperties(pf, asMap(pdef.get("properties")));
                            Map<String, Object> pinfo = new LinkedHashMap<>();
                            pinfo.put("tag", pf.tag());
                            pinfo.put("type", safeStr(pf.getType()));
                            plotSummaries.add(pinfo);
                        }
                        if ("run".equals(subAction)) {
                            pg.run();
                        }
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("tag", pg.tag());
                        item.put("type", safeStr(pg.getType()));
                        item.put("plots", plotSummaries);
                        results.add(item);
                    }
                } else if ("export_data".equals(action)) {
                    String type = asString(step.get("type"), "Data");
                    if ("Image".equalsIgnoreCase(type)) {
                        throw new WorkflowFailure(
                            "API_UNSUPPORTED",
                            "postprocess",
                            i,
                            action,
                            tag,
                            "Image export is unsupported inside non-graphics run-workflow; use the export-image command instead",
                            null
                        );
                    }
                    String outputPath = asString(step.get("output_path"), "");
                    if (outputPath.isEmpty()) {
                        throw new IllegalArgumentException("export_data requires 'output_path'");
                    }
                    if (tag.isEmpty()) tag = model.result().export().uniquetag("exp1");
                    ExportFeature ef = hasTag(model.result().export().tags(), tag)
                        ? model.result().export(tag)
                        : model.result().export().create(tag, type);
                    applyProperties(ef, asMap(step.get("properties")));
                    ef.set("filename", outputPath);
                    ef.run();
                    exportedFiles.add(outputPath);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("tag", ef.tag());
                    item.put("type", safeStr(ef.getType()));
                    item.put("output_path", outputPath);
                    results.add(item);
                } else if ("report".equals(action)) {
                    String rAct = subAction.isEmpty() ? "create" : subAction;
                    String type = asString(step.get("type"), "Report");
                    if (tag.isEmpty()) throw new IllegalArgumentException("report step requires 'tag'");
                    if ("remove".equals(rAct)) {
                        model.result().report().remove(tag);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", rAct);
                        item.put("tag", tag);
                        results.add(item);
                    } else {
                        ReportFeature rpt = hasTag(model.result().report().tags(), tag)
                            ? model.result().report(tag)
                            : model.result().report().create(tag, type);
                        applyProperties(rpt, asMap(step.get("properties")));
                        String ftag = asStringOrNull(step.get("feature_tag"));
                        String ftype = asStringOrNull(step.get("feature_type"));
                        String[] fpath = toStringArray(step.get("feature_path"));
                        if ("add_feature".equals(rAct) || (ftag != null && !ftag.isEmpty() && ftype != null && !ftype.isEmpty())) {
                            if (ftag == null || ftag.isEmpty() || ftype == null || ftype.isEmpty()) {
                                throw new IllegalArgumentException("report add_feature requires 'feature_tag' and 'feature_type'");
                            }
                            ReportFeature target = rpt;
                            if (fpath != null) {
                                for (String seg : fpath) {
                                    if (seg != null && !seg.isEmpty()) target = target.feature(seg);
                                }
                            }
                            ReportFeature child = hasTag(target.feature().tags(), ftag)
                                ? target.feature(ftag)
                                : target.create(ftag, ftype);
                            applyProperties(child, asMap(step.get("properties")));
                        }
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("action", action);
                        item.put("sub_action", rAct);
                        item.put("tag", rpt.tag());
                        item.put("type", safeStr(rpt.getType()));
                        if ("export_template".equals(rAct)) {
                            String tpath = asString(step.get("template_path"), "");
                            if (tpath.isEmpty()) throw new IllegalArgumentException("report export_template requires 'template_path'");
                            rpt.exportTemplateFile(tpath);
                            item.put("template_path", tpath);
                        } else if ("import_template".equals(rAct)) {
                            String tpath = asStringOrNull(step.get("template_path"));
                            if (tpath != null && !tpath.isEmpty()) rpt.importTemplateFile(tpath);
                            else rpt.importTemplateFile();
                        } else if ("run".equals(rAct) || "generate".equals(rAct)) {
                            String outPath = asStringOrNull(step.get("output_path"));
                            if (outPath != null && !outPath.isEmpty()) {
                                if (rpt.hasProperty("format")) {
                                    String lower = outPath.toLowerCase(Locale.ROOT);
                                    Map<String, Object> pmap = asMap(step.get("properties"));
                                    if (!pmap.containsKey("format")) {
                                        if (lower.endsWith(".html") || lower.endsWith(".htm")) rpt.set("format", "html");
                                        else if (lower.endsWith(".docx")) rpt.set("format", "docx");
                                        else if (lower.endsWith(".pptx")) rpt.set("format", "pptx");
                                    }
                                }
                                if (rpt.hasProperty("filename")) {
                                    rpt.set("filename", outPath);
                                }
                            }
                            if ("generate".equals(rAct)) rpt.generate();
                            else rpt.run();
                            if (outPath != null && !outPath.isEmpty()) {
                                exportedFiles.add(outPath);
                                item.put("output_path", outPath);
                            }
                        }
                        results.add(item);
                    }
                } else if ("color_table".equals(action)) {
                    throw new WorkflowFailure(
                        "API_UNSUPPORTED",
                        "postprocess",
                        i,
                        action,
                        tag,
                        "Results.colorTable() / ColorTableFeature is not available in COMSOL 6.0.",
                        null
                    );
                } else if ("result_param".equals(action)) {
                    String rpAct = subAction.isEmpty() ? "set" : subAction;
                    ResultParam rp = model.result().param();
                    String name = asString(step.get("name"), "");
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("sub_action", rpAct);
                    if ("set".equals(rpAct)) {
                        String expr = asString(step.get("expr"), "");
                        String descr = asStringOrNull(step.get("descr"));
                        if (name.isEmpty() || expr.isEmpty()) throw new IllegalArgumentException("result_param set requires 'name' and 'expr'");
                        if (descr != null) rp.set(name, expr, descr);
                        else rp.set(name, expr);
                        item.put("name", name);
                        item.put("expr", safeStr(rp.get(name)));
                        try { item.put("value", Double.valueOf(rp.evaluate(name))); } catch (Throwable ignored) {}
                        try { item.put("unit", safeStr(rp.evaluateUnit(name))); } catch (Throwable ignored) {}
                    } else if ("evaluate".equals(rpAct)) {
                        if (name.isEmpty()) throw new IllegalArgumentException("result_param evaluate requires 'name'");
                        item.put("name", name);
                        item.put("value", Double.valueOf(rp.evaluate(name)));
                        try { item.put("unit", safeStr(rp.evaluateUnit(name))); } catch (Throwable ignored) {}
                    } else if ("remove".equals(rpAct)) {
                        rp.remove(name);
                        item.put("name", name);
                    } else if ("clear".equals(rpAct)) {
                        rp.clear();
                    } else if ("load_file".equals(rpAct)) {
                        rp.loadFile(asString(step.get("file_path"), ""));
                    } else if ("save_file".equals(rpAct)) {
                        rp.saveFile(asString(step.get("file_path"), ""));
                    } else {
                        throw new IllegalArgumentException("Unknown result_param sub_action: " + rpAct);
                    }
                    results.add(item);
                } else if ("configuration".equals(action)) {
                    throw new WorkflowFailure(
                        "API_UNSUPPORTED",
                        "postprocess",
                        i,
                        action,
                        tag,
                        "Results.configuration() / ConfigurationFeature is not available in COMSOL 6.0.",
                        null
                    );
                } else {
                    throw new IllegalArgumentException("Unknown postprocess action: " + action);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "postprocess", i, action, tag, "Postprocess step failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static final int SCOPE_DEFAULT = 0;
    private static final int SCOPE_COMPONENT = 1;
    private static final int SCOPE_MODEL = 2;

    private static boolean compCatHasTag(ModelNode comp, String category, String tag) {
        if (comp == null || tag == null || tag.isEmpty()) return false;
        try {
            if ("func".equals(category)) return hasTag(comp.func().tags(), tag);
            if ("selection".equals(category)) return hasTag(comp.selection().tags(), tag);
            if ("coordSystem".equals(category)) return hasTag(comp.coordSystem().tags(), tag);
            if ("variable".equals(category)) return hasTag(comp.variable().tags(), tag);
            if ("cpl".equals(category)) return hasTag(comp.cpl().tags(), tag);
            if ("pair".equals(category)) return hasTag(comp.pair().tags(), tag);
            if ("common".equals(category)) return hasTag(comp.common().tags(), tag);
            if ("probe".equals(category)) return hasTag(comp.probe().tags(), tag);
            if ("massProp".equals(category)) return hasTag(comp.massProp().tags(), tag);
            if ("extraDim".equals(category)) return hasTag(comp.extraDim().tags(), tag);
            if ("view".equals(category)) return hasTag(comp.view().tags(), tag);
            if ("material".equals(category)) return hasTag(comp.material().tags(), tag);
        } catch (Throwable ignored) {}
        return false;
    }

    private static boolean anyCompCatHasTag(Model model, String category, String tag) {
        if (tag == null || tag.isEmpty()) return false;
        try {
            String[] ctags = model.component().tags();
            if (ctags == null) return false;
            for (String ct : ctags) {
                if (compCatHasTag(model.component(ct), category, tag)) return true;
            }
        } catch (Throwable ignored) {}
        return false;
    }

    private static boolean modelCatHasTag(Model model, String category, String tag) {
        if (tag == null || tag.isEmpty()) return false;
        try {
            if ("func".equals(category)) return hasTag(model.func().tags(), tag);
            if ("selection".equals(category)) return hasTag(model.selection().tags(), tag);
            if ("coordSystem".equals(category)) return hasTag(model.coordSystem().tags(), tag);
            if ("variable".equals(category)) return hasTag(model.variable().tags(), tag);
            if ("cpl".equals(category)) return hasTag(model.cpl().tags(), tag);
            if ("pair".equals(category)) return hasTag(model.pair().tags(), tag);
            if ("common".equals(category)) return hasTag(model.common().tags(), tag);
            if ("probe".equals(category)) return hasTag(model.probe().tags(), tag);
            if ("massProp".equals(category)) return hasTag(model.massProp().tags(), tag);
            if ("extraDim".equals(category)) return hasTag(model.extraDim().tags(), tag);
            if ("view".equals(category)) return hasTag(model.view().tags(), tag);
            if ("material".equals(category)) return hasTag(model.material().tags(), tag);
        } catch (Throwable ignored) {}
        return false;
    }

    private static Object resolveDualScopeOwner(Model model, String category, int scopeMode, String compTag, String tag) {
        if (scopeMode == SCOPE_COMPONENT) {
            if (compTag == null || compTag.isEmpty() || !hasTag(model.component().tags(), compTag)) return null;
            ModelNode comp = model.component(compTag);
            return compCatHasTag(comp, category, tag) ? comp : null;
        }
        if (scopeMode == SCOPE_MODEL) {
            return (modelCatHasTag(model, category, tag) && !anyCompCatHasTag(model, category, tag)) ? model : null;
        }
        if (compTag != null && !compTag.isEmpty() && hasTag(model.component().tags(), compTag)) {
            ModelNode comp = model.component(compTag);
            if (compCatHasTag(comp, category, tag)) return comp;
        }
        if (modelCatHasTag(model, category, tag) && !anyCompCatHasTag(model, category, tag)) return model;
        return null;
    }

    private static boolean isDualScopeCategory(String cat) {
        return "func".equals(cat) || "selection".equals(cat) || "coordSystem".equals(cat)
            || "variable".equals(cat) || "cpl".equals(cat) || "pair".equals(cat)
            || "common".equals(cat) || "probe".equals(cat) || "massProp".equals(cat)
            || "extraDim".equals(cat) || "view".equals(cat) || "material".equals(cat);
    }

    private static boolean isComponentOnlyCategory(String cat) {
        return "geom".equals(cat) || "mesh".equals(cat) || "physics".equals(cat) || "multiphysics".equals(cat);
    }

    private static boolean isUnsupported60Category(String cat) {
        return "envmap".equals(cat)
            || "colorTable".equals(cat)
            || "configuration".equals(cat);
    }

    private static boolean isKnownCategory(String cat) {
        return "param".equals(cat) || "file".equals(cat) || "nodeGroup".equals(cat) || "unitSystem".equals(cat)
            || "study".equals(cat) || "sol".equals(cat) || "batch".equals(cat) || "solverEvent".equals(cat)
            || "result".equals(cat) || "dataset".equals(cat) || "numerical".equals(cat) || "table".equals(cat)
            || "evaluationGroup".equals(cat) || "export".equals(cat) || "component".equals(cat)
            || "report".equals(cat) || "resultParam".equals(cat)
            || "thermodynamics".equals(cat) || "externalInterface".equals(cat)
            || "reduced".equals(cat) || "hist".equals(cat) || "savePoint".equals(cat)
            || "methodCall".equals(cat) || "form".equals(cat)
            || "frame".equals(cat) || "shape".equals(cat) || "field".equals(cat) || "weak".equals(cat)
            || "constr".equals(cat) || "ode".equals(cat) || "init".equals(cat) || "coeff".equals(cat)
            || "intRule".equals(cat) || "elem".equals(cat) || "elementSet".equals(cat)
            || "bem".equals(cat) || "group".equals(cat) || "opt".equals(cat)
            || isUnsupported60Category(cat)
            || isComponentOnlyCategory(cat) || isDualScopeCategory(cat);
    }

    private static List<Map<String, Object>> runNodeOpsStage(Model model, String defaultCompTag, List<Map<String, Object>> ops) {
        List<Map<String, Object>> results = new ArrayList<>();
        for (int i = 0; i < ops.size(); i++) {
            Map<String, Object> step = ops.get(i);
            String action = asString(step.get("action"), "");
            String category = asString(step.get("category"), "");
            String tag = asString(step.get("tag"), "");
            int scopeMode;
            String compTag;
            if (step.containsKey("comp_tag")) {
                Object rawComp = step.get("comp_tag");
                String rawStr = asString(rawComp, "");
                if (rawComp == null || rawStr.isEmpty()) {
                    scopeMode = SCOPE_MODEL;
                    compTag = "";
                } else {
                    scopeMode = SCOPE_COMPONENT;
                    compTag = rawStr;
                }
            } else {
                scopeMode = SCOPE_DEFAULT;
                compTag = defaultCompTag;
            }
            try {
                if (action.isEmpty() || category.isEmpty() || tag.isEmpty()) {
                    throw new IllegalArgumentException("node_ops requires 'action', 'category', and 'tag'");
                }
                if (isUnsupported60Category(category)) {
                    throw new WorkflowFailure(
                        "API_UNSUPPORTED",
                        "node_ops",
                        i,
                        action,
                        tag,
                        "Category '" + category + "' is not available in COMSOL 6.0.",
                        null
                    );
                }
                String[] fpath = toStringArray(step.get("feature_path"));
                String ftag = (fpath != null && fpath.length >= 1) ? fpath[0] : null;
                String sftag = (fpath != null && fpath.length >= 2) ? fpath[1] : null;

                if ("remove".equals(action)) {
                    removeByCategory(model, category, scopeMode, compTag, tag, fpath, i);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("category", category);
                    item.put("tag", tag);
                    results.add(item);
                } else if ("duplicate".equals(action)) {
                    String newTag = asString(step.get("new_tag"), "");
                    if (newTag.isEmpty()) throw new IllegalArgumentException("node_ops duplicate requires 'new_tag'");
                    duplicateByCategory(model, category, scopeMode, compTag, tag, newTag, i);
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("category", category);
                    item.put("tag", tag);
                    item.put("new_tag", newTag);
                    results.add(item);
                } else {
                    Object node = resolveByCategory(model, category, scopeMode, compTag, tag, ftag, sftag);
                    if (node != null && fpath != null && fpath.length > 2) {
                        node = walkRemainingPath(node, fpath, 2);
                    }
                    if (node == null) {
                        throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", i, action, tag, "Node not found for category '" + category + "', tag '" + tag + "'", null);
                    }
                    if ("set_active".equals(action)) {
                        boolean active = asBoolean(step.get("active"), true);
                        node.getClass().getMethod("active", boolean.class).invoke(node, Boolean.valueOf(active));
                    } else if ("set_label".equals(action)) {
                        String lbl = asString(step.get("label"), "");
                        node.getClass().getMethod("label", String.class).invoke(node, lbl);
                    } else if ("modify_properties".equals(action)) {
                        Map<String, Object> props = asMap(step.get("properties"));
                        if (node instanceof PropFeature) applyProperties((PropFeature) node, props);
                        else if (node instanceof ParameterEntity) applyParamEntityProperties((ParameterEntity) node, props);
                        else if (node instanceof Pair) applyPairProperties((Pair) node, props, "node_ops", i, action);
                        else throw new IllegalArgumentException("Node type does not support generic property modification: " + node.getClass().getName());
                    } else {
                        throw new IllegalArgumentException("Unknown node_ops action: " + action);
                    }
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("action", action);
                    item.put("category", category);
                    item.put("tag", tag);
                    results.add(item);
                }
            } catch (WorkflowFailure wf) {
                throw wf;
            } catch (Throwable t) {
                throw new WorkflowFailure("INVALID_PARAMETER", "node_ops", i, action, tag, "Node operation failed: " + t.getMessage(), t);
            }
        }
        return results;
    }

    private static void removeByCategory(
        Model model, String category, int scopeMode, String compTag, String tag, String[] fpath, int stepIdx
    ) throws Exception {
        if (isUnsupported60Category(category)) {
            throw new WorkflowFailure("API_UNSUPPORTED", "node_ops", stepIdx, "remove", tag, "Category '" + category + "' is not available in COMSOL 6.0.", null);
        }
        if (fpath != null && fpath.length > 0) {
            if ("multiphysics".equals(category)) {
                throw new WorkflowFailure("API_UNSUPPORTED", "node_ops", stepIdx, "remove", tag, "Nested multiphysics subfeatures are not available in COMSOL 6.0.", null);
            }
            String parentFtag = fpath.length >= 2 ? fpath[fpath.length - 2] : null;
            Object parent = resolveByCategory(model, category, scopeMode, compTag, tag, parentFtag, null);
            if (fpath.length > 2) {
                parent = resolveByCategory(model, category, scopeMode, compTag, tag, fpath[0], null);
                parent = walkRemainingPath(parent, fpath, 1, fpath.length - 1);
            } else if (fpath.length == 1) {
                parent = resolveByCategory(model, category, scopeMode, compTag, tag, null, null);
            }
            if (parent == null) {
                throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Parent node not found for category '" + category + "', tag '" + tag + "'", null);
            }
            String leaf = fpath[fpath.length - 1];
            Object flist = parent.getClass().getMethod("feature").invoke(parent);
            flist.getClass().getMethod("remove", String.class).invoke(flist, leaf);
            return;
        }
        if (isDualScopeCategory(category)) {
            Object owner = resolveDualScopeOwner(model, category, scopeMode, compTag, tag);
            if (owner == null) {
                throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Node not found in requested scope for category '" + category + "', tag '" + tag + "'", null);
            }
            if (owner instanceof ModelNode) {
                ModelNode comp = (ModelNode) owner;
                if ("func".equals(category)) comp.func().remove(tag);
                else if ("selection".equals(category)) comp.selection().remove(tag);
                else if ("coordSystem".equals(category)) comp.coordSystem().remove(tag);
                else if ("variable".equals(category)) comp.variable().remove(tag);
                else if ("cpl".equals(category)) comp.cpl().remove(tag);
                else if ("pair".equals(category)) comp.pair().remove(tag);
                else if ("common".equals(category)) comp.common().remove(tag);
                else if ("probe".equals(category)) comp.probe().remove(tag);
                else if ("massProp".equals(category)) comp.massProp().remove(tag);
                else if ("extraDim".equals(category)) comp.extraDim().remove(tag);
                else if ("view".equals(category)) comp.view().remove(tag);
                else if ("material".equals(category)) comp.material().remove(tag);
            } else {
                if ("func".equals(category)) model.func().remove(tag);
                else if ("selection".equals(category)) model.selection().remove(tag);
                else if ("coordSystem".equals(category)) model.coordSystem().remove(tag);
                else if ("variable".equals(category)) model.variable().remove(tag);
                else if ("cpl".equals(category)) model.cpl().remove(tag);
                else if ("pair".equals(category)) model.pair().remove(tag);
                else if ("common".equals(category)) model.common().remove(tag);
                else if ("probe".equals(category)) model.probe().remove(tag);
                else if ("massProp".equals(category)) model.massProp().remove(tag);
                else if ("extraDim".equals(category)) model.extraDim().remove(tag);
                else if ("view".equals(category)) model.view().remove(tag);
                else if ("material".equals(category)) model.material().remove(tag);
            }
            return;
        }
        if (isComponentOnlyCategory(category)) {
            if (scopeMode == SCOPE_MODEL || compTag == null || compTag.isEmpty() || !hasTag(model.component().tags(), compTag)) {
                throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Component node not found for category '" + category + "', tag '" + tag + "'", null);
            }
            ModelNode comp = model.component(compTag);
            if ("geom".equals(category)) {
                if (!hasTag(comp.geom().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Geometry '" + tag + "' not found in '" + compTag + "'", null);
                comp.geom().remove(tag);
            } else if ("physics".equals(category)) {
                if (!hasTag(comp.physics().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Physics '" + tag + "' not found in '" + compTag + "'", null);
                comp.physics().remove(tag);
            } else if ("multiphysics".equals(category)) {
                if (!hasTag(comp.multiphysics().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Multiphysics '" + tag + "' not found in '" + compTag + "'", null);
                comp.multiphysics().remove(tag);
            } else if ("mesh".equals(category)) {
                if (!hasTag(comp.mesh().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Mesh '" + tag + "' not found in '" + compTag + "'", null);
                comp.mesh().remove(tag);
            }
            return;
        }
        if (scopeMode == SCOPE_COMPONENT) {
            throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "remove", tag, "Global category '" + category + "' is not scoped under component '" + compTag + "'", null);
        }
        if ("component".equals(category)) model.component().remove(tag);
        else if ("file".equals(category)) model.file().remove(tag);
        else if ("nodeGroup".equals(category)) model.nodeGroup().remove(tag);
        else if ("study".equals(category)) model.study().remove(tag);
        else if ("sol".equals(category)) model.sol().remove(tag);
        else if ("batch".equals(category)) model.batch().remove(tag);
        else if ("solverEvent".equals(category)) model.solverEvent().remove(tag);
        else if ("dataset".equals(category)) model.result().dataset().remove(tag);
        else if ("numerical".equals(category)) model.result().numerical().remove(tag);
        else if ("table".equals(category)) model.result().table().remove(tag);
        else if ("evaluationGroup".equals(category)) model.result().evaluationGroup().remove(tag);
        else if ("result".equals(category)) model.result().remove(tag);
        else if ("export".equals(category)) model.result().export().remove(tag);
        else if ("report".equals(category)) model.result().report().remove(tag);
        else if ("thermodynamics".equals(category)) model.thermodynamics().feature().remove(tag);
        else if ("reduced".equals(category)) model.reduced().remove(tag);
        else if ("externalInterface".equals(category)) model.externalInterface().remove(tag);
        else if ("savePoint".equals(category)) model.savePoint().remove(tag);
        else if ("methodCall".equals(category)) model.methodCall().remove(tag);
        else if ("form".equals(category)) model.form().remove(tag);
        else if ("frame".equals(category)) model.frame().remove(tag);
        else if ("shape".equals(category)) model.shape().remove(tag);
        else if ("field".equals(category)) model.field().remove(tag);
        else if ("weak".equals(category)) model.weak().remove(tag);
        else if ("constr".equals(category)) model.constr().remove(tag);
        else if ("ode".equals(category)) model.ode().remove(tag);
        else if ("init".equals(category)) model.init().remove(tag);
        else if ("coeff".equals(category)) model.coeff().remove(tag);
        else if ("intRule".equals(category)) model.intRule().remove(tag);
        else if ("elem".equals(category)) model.elem().remove(tag);
        else if ("elementSet".equals(category)) model.elementSet().remove(tag);
        else if ("bem".equals(category)) model.bem().remove(tag);
        else if ("group".equals(category)) model.group().remove(tag);
        else throw new IllegalArgumentException("Unsupported remove category: " + category);
    }

    private static Object walkRemainingPath(Object node, String[] parts, int startIdx, int endIdx) {
        Object curr = node;
        for (int i = startIdx; i < endIdx && curr != null; i++) {
            String seg = parts[i];
            if (seg == null || seg.isEmpty()) continue;
            try {
                if (curr instanceof GeomFeature && "WorkPlane".equals(((GeomFeature) curr).getType())) {
                    curr = ((GeomFeature) curr).geom().feature(seg);
                } else {
                    curr = curr.getClass().getMethod("feature", String.class).invoke(curr, seg);
                }
            } catch (Throwable ignored) {
                return null;
            }
        }
        return curr;
    }

    private static void duplicateByCategory(
        Model model, String category, int scopeMode, String compTag, String tag, String newTag, int stepIdx
    ) throws Exception {
        if (isUnsupported60Category(category)) {
            throw new WorkflowFailure("API_UNSUPPORTED", "node_ops", stepIdx, "duplicate", tag, "Category '" + category + "' is not available in COMSOL 6.0.", null);
        }
        if (isDualScopeCategory(category)) {
            Object owner = resolveDualScopeOwner(model, category, scopeMode, compTag, tag);
            if (owner == null) {
                throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Node not found in requested scope for category '" + category + "', tag '" + tag + "'", null);
            }
            if (owner instanceof ModelNode) {
                ModelNode comp = (ModelNode) owner;
                if ("func".equals(category)) comp.func().duplicate(newTag, tag);
                else if ("selection".equals(category)) comp.selection().duplicate(newTag, tag);
                else if ("coordSystem".equals(category)) comp.coordSystem().duplicate(newTag, tag);
                else if ("variable".equals(category)) comp.variable().duplicate(newTag, tag);
                else if ("cpl".equals(category)) comp.cpl().duplicate(newTag, tag);
                else if ("pair".equals(category)) comp.pair().duplicate(newTag, tag);
                else if ("common".equals(category)) comp.common().duplicate(newTag, tag);
                else if ("probe".equals(category)) comp.probe().duplicate(newTag, tag);
                else if ("massProp".equals(category)) comp.massProp().duplicate(newTag, tag);
                else if ("extraDim".equals(category)) comp.extraDim().duplicate(newTag, tag);
                else if ("view".equals(category)) comp.view().duplicate(newTag, tag);
                else if ("material".equals(category)) comp.material().duplicate(newTag, tag);
            } else {
                if ("func".equals(category)) model.func().duplicate(newTag, tag);
                else if ("selection".equals(category)) model.selection().duplicate(newTag, tag);
                else if ("coordSystem".equals(category)) model.coordSystem().duplicate(newTag, tag);
                else if ("variable".equals(category)) model.variable().duplicate(newTag, tag);
                else if ("cpl".equals(category)) model.cpl().duplicate(newTag, tag);
                else if ("pair".equals(category)) model.pair().duplicate(newTag, tag);
                else if ("common".equals(category)) model.common().duplicate(newTag, tag);
                else if ("probe".equals(category)) model.probe().duplicate(newTag, tag);
                else if ("massProp".equals(category)) model.massProp().duplicate(newTag, tag);
                else if ("extraDim".equals(category)) model.extraDim().duplicate(newTag, tag);
                else if ("view".equals(category)) model.view().duplicate(newTag, tag);
                else if ("material".equals(category)) model.material().duplicate(newTag, tag);
            }
            return;
        }
        if (isComponentOnlyCategory(category)) {
            if (scopeMode == SCOPE_MODEL || compTag == null || compTag.isEmpty() || !hasTag(model.component().tags(), compTag)) {
                throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Component node not found for category '" + category + "', tag '" + tag + "'", null);
            }
            ModelNode comp = model.component(compTag);
            if ("geom".equals(category)) {
                if (!hasTag(comp.geom().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Geometry '" + tag + "' not found in '" + compTag + "'", null);
                comp.geom().duplicate(newTag, tag);
            } else if ("physics".equals(category)) {
                if (!hasTag(comp.physics().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Physics '" + tag + "' not found in '" + compTag + "'", null);
                comp.physics().duplicate(newTag, tag);
            } else if ("multiphysics".equals(category)) {
                if (!hasTag(comp.multiphysics().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Multiphysics '" + tag + "' not found in '" + compTag + "'", null);
                comp.multiphysics().duplicate(newTag, tag);
            } else if ("mesh".equals(category)) {
                if (!hasTag(comp.mesh().tags(), tag)) throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Mesh '" + tag + "' not found in '" + compTag + "'", null);
                comp.mesh().duplicate(newTag, tag);
            }
            return;
        }
        if (scopeMode == SCOPE_COMPONENT) {
            throw new WorkflowFailure("NODE_NOT_FOUND", "node_ops", stepIdx, "duplicate", tag, "Global category '" + category + "' is not scoped under component '" + compTag + "'", null);
        }
        if ("component".equals(category)) model.component().duplicate(newTag, tag);
        else if ("study".equals(category)) model.study().duplicate(newTag, tag);
        else if ("sol".equals(category)) model.sol().duplicate(newTag, tag);
        else if ("dataset".equals(category)) model.result().dataset().duplicate(newTag, tag);
        else if ("numerical".equals(category)) model.result().numerical().duplicate(newTag, tag);
        else if ("table".equals(category)) model.result().table().duplicate(newTag, tag);
        else if ("evaluationGroup".equals(category)) model.result().evaluationGroup().duplicate(newTag, tag);
        else if ("result".equals(category)) model.result().duplicate(newTag, tag);
        else if ("export".equals(category)) model.result().export().duplicate(newTag, tag);
        else if ("report".equals(category)) model.result().report().duplicate(newTag, tag);
        else if ("reduced".equals(category)) model.reduced().duplicate(newTag, tag);
        else if ("externalInterface".equals(category)) model.externalInterface().duplicate(newTag, tag);
        else if ("methodCall".equals(category)) model.methodCall().duplicate(newTag, tag);
        else if ("form".equals(category)) model.form().duplicate(newTag, tag);
        else throw new IllegalArgumentException("Unsupported duplicate category: " + category);
    }

    private static Map<String, Object> readNumericalFeature(NumericalFeature nf, String datasetTag, String[] exprs) {
        double[][] real = nf.getReal();
        double[][] imag = null;
        try {
            if (nf.isComplex()) {
                imag = nf.getImag();
            }
        } catch (Throwable ignored) {}
        String[] units = new String[0];
        try {
            if (nf.hasProperty("unit")) {
                units = nf.getStringArray("unit");
            }
        } catch (Throwable ignored) {}
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tag", nf.tag());
        out.put("type", safeStr(nf.getType()));
        out.put("dataset_tag", datasetTag);
        out.put("expressions", Arrays.asList(exprs));
        out.put("units", units != null ? Arrays.asList(units) : Collections.<String>emptyList());
        out.put("real", real);
        out.put("imag", imag);
        return out;
    }

    // -----------------------------------------------------------------------
    // 4. inspect-node
    // -----------------------------------------------------------------------

    public static void handleInspectNode(String modelPath, String targetArg) {
        try {
            Map<String, Object> target = decodeJsonObject(targetArg);
            Model model;
            try {
                ModelUtil.clear();
                model = ModelUtil.loadCopy("Model", modelPath);
            } catch (Throwable loadErr) {
                String msg = loadErr.getMessage() != null ? loadErr.getMessage() : "";
                String lower = msg.toLowerCase(Locale.ROOT);
                if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                    ComsolBridge60.outputError("MODEL_NOT_FOUND", "Model file not found: " + modelPath, ComsolBridge60.getStackTrace(loadErr));
                } else {
                    ComsolBridge60.outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, ComsolBridge60.getStackTrace(loadErr));
                }
                return;
            }

            Object node = resolveNodeTarget(model, target);
            if (node == null) {
                ComsolBridge60.outputError(
                    "NODE_NOT_FOUND",
                    "Requested model node not found: " + toJson(target),
                    "Components=" + Arrays.toString(model.component().tags())
                );
                return;
            }

            Map<String, Object> info = inspectEntity(node);
            info.put("status", "SUCCESS");
            info.put("operation", "inspect_node");
            info.put("model_path", modelPath);
            info.put("node_path", asString(target.get("node_path"), asString(target.get("tag"), "")));
            ComsolBridge60.emitResult(toJson(info));
        } catch (WorkflowFailure wf) {
            ComsolBridge60.outputError(wf.errorCode, wf.getMessage(), ComsolBridge60.getStackTrace(wf));
        } catch (IllegalArgumentException e) {
            ComsolBridge60.outputError("INVALID_PARAMETER", "Invalid inspect-node target: " + e.getMessage(), ComsolBridge60.getStackTrace(e));
        } catch (Throwable t) {
            ComsolBridge60.outputError("MODEL_VALIDATION_FAILED", "Failed to inspect node: " + t.getMessage(), ComsolBridge60.getStackTrace(t));
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    private static Object resolveNodeTarget(Model model, Map<String, Object> target) {
        String category = asStringOrNull(target.get("category"));
        int explicitScopeMode;
        String explicitCompTag;
        if (target.containsKey("comp_tag")) {
            Object rawComp = target.get("comp_tag");
            String rawStr = asString(rawComp, "");
            if (rawComp == null || rawStr.isEmpty()) {
                explicitScopeMode = SCOPE_MODEL;
                explicitCompTag = "";
            } else {
                explicitScopeMode = SCOPE_COMPONENT;
                explicitCompTag = rawStr;
            }
        } else {
            explicitScopeMode = SCOPE_DEFAULT;
            explicitCompTag = "comp1";
        }
        String tag = asStringOrNull(target.get("tag"));
        String featureTag = asStringOrNull(target.get("feature_tag"));
        String subfeatureTag = asStringOrNull(target.get("subfeature_tag"));
        String[] featurePath = toStringArray(target.get("feature_path"));

        if (category != null && !category.isEmpty()) {
            Object base = resolveByCategory(model, category, explicitScopeMode, explicitCompTag, tag != null ? tag : "", featureTag, subfeatureTag);
            if (base != null && featurePath != null && featurePath.length > 0 && featureTag == null) {
                return walkRemainingPath(base, featurePath, 0);
            }
            return base;
        }

        String nodePath = asString(target.get("node_path"), "");
        if (nodePath.isEmpty()) return null;

        if ("model".equals(nodePath) || "/".equals(nodePath)) return model;

        String[] parts = nodePath.split("/");
        if (parts.length == 0) return null;
        String first = parts[0];

        if ("model".equals(first)) {
            if (parts.length == 1) return model;
            String cat = parts[1];
            String t = parts.length >= 3 ? parts[2] : "";
            String ft = parts.length >= 4 ? parts[3] : null;
            String sft = parts.length >= 5 ? parts[4] : null;
            Object res = resolveByCategory(model, cat, SCOPE_MODEL, "", t, ft, sft);
            return walkRemainingPath(res, parts, 5);
        }

        if (hasTag(model.component().tags(), first)) {
            ModelNode comp = model.component(first);
            if (parts.length == 1) return comp;
            String cat = parts[1];
            String t = parts.length >= 3 ? parts[2] : "";
            if ("physics".equals(cat) && parts.length >= 5 && ("prop".equals(parts[3]) || "field".equals(parts[3]))) {
                try {
                    if (!hasTag(comp.physics().tags(), t)) return null;
                    Physics p = comp.physics(t);
                    return "prop".equals(parts[3]) ? p.prop(parts[4]) : p.field(parts[4]);
                } catch (Throwable ignored) {
                    return null;
                }
            }
            String ft = parts.length >= 4 ? parts[3] : null;
            String sft = parts.length >= 5 ? parts[4] : null;
            Object res = resolveByCategory(model, cat, SCOPE_COMPONENT, first, t, ft, sft);
            return walkRemainingPath(res, parts, 5);
        }

        if (isKnownCategory(first)) {
            String t = parts.length >= 2 ? parts[1] : "";
            String ft = parts.length >= 3 ? parts[2] : null;
            String sft = parts.length >= 4 ? parts[3] : null;
            if ("physics".equals(first) && parts.length >= 4 && ("prop".equals(parts[2]) || "field".equals(parts[2]))) {
                if (explicitScopeMode == SCOPE_MODEL || explicitCompTag.isEmpty() || !hasTag(model.component().tags(), explicitCompTag)) return null;
                try {
                    Physics p = model.component(explicitCompTag).physics(t);
                    return "prop".equals(parts[2]) ? p.prop(parts[3]) : p.field(parts[3]);
                } catch (Throwable ignored) {
                    return null;
                }
            }
            Object res = resolveByCategory(model, first, explicitScopeMode, explicitCompTag, t, ft, sft);
            return walkRemainingPath(res, parts, 4);
        }

        if (parts.length >= 2 && isKnownCategory(parts[1])) {
            return null;
        }

        if (hasTag(model.study().tags(), first)) {
            return resolveByCategory(model, "study", SCOPE_DEFAULT, explicitCompTag, first, parts.length >= 2 ? parts[1] : null, parts.length >= 3 ? parts[2] : null);
        }
        if (hasTag(model.sol().tags(), first)) {
            Object res = resolveByCategory(model, "sol", SCOPE_DEFAULT, explicitCompTag, first, parts.length >= 2 ? parts[1] : null, parts.length >= 3 ? parts[2] : null);
            return walkRemainingPath(res, parts, 3);
        }
        if (hasTag(model.result().tags(), first)) {
            return resolveByCategory(model, "result", SCOPE_DEFAULT, explicitCompTag, first, parts.length >= 2 ? parts[1] : null, parts.length >= 3 ? parts[2] : null);
        }

        if (nodePath.startsWith("/")) {
            try {
                Object byApi = model.getEntityFromModelPath(nodePath);
                if (byApi != null) return byApi;
            } catch (Throwable ignored) {}
        }
        return null;
    }

    private static Object walkRemainingPath(Object node, String[] parts, int startIdx) {
        return walkRemainingPath(node, parts, startIdx, parts.length);
    }

    private static Object resolveByCategory(
        Model model, String category, int scopeMode, String compTag, String tag, String featureTag, String subfeatureTag
    ) {
        if (isUnsupported60Category(category)) {
            throw new WorkflowFailure(
                "API_UNSUPPORTED",
                "inspect_node",
                0,
                "inspect",
                tag != null ? tag : "",
                "Category '" + category + "' is not available in COMSOL 6.0.",
                null
            );
        }
        try {
            if ("model".equals(category)) {
                return scopeMode == SCOPE_COMPONENT ? null : model;
            }
            if ("unitSystem".equals(category)) {
                if (scopeMode == SCOPE_COMPONENT) {
                    if (compTag == null || compTag.isEmpty() || !hasTag(model.component().tags(), compTag)) return null;
                    if (tag == null || tag.isEmpty() || "base".equals(tag)) return model.component(compTag).baseSystem();
                    return null;
                }
                if (tag == null || tag.isEmpty() || "base".equals(tag)) return model.baseSystem();
                return model.unitSystem(tag);
            }
            if (isComponentOnlyCategory(category)) {
                if (scopeMode == SCOPE_MODEL || compTag == null || compTag.isEmpty() || !hasTag(model.component().tags(), compTag)) {
                    return null;
                }
                ModelNode comp = model.component(compTag);
                if ("physics".equals(category)) {
                    if (!hasTag(comp.physics().tags(), tag)) return null;
                    Physics p = comp.physics(tag);
                    if (featureTag == null || featureTag.isEmpty()) return p;
                    if ("prop".equals(featureTag) && subfeatureTag != null && !subfeatureTag.isEmpty()) return p.prop(subfeatureTag);
                    if ("field".equals(featureTag) && subfeatureTag != null && !subfeatureTag.isEmpty()) return p.field(subfeatureTag);
                    PhysicsFeature pf = p.feature(featureTag);
                    if (subfeatureTag != null && !subfeatureTag.isEmpty()) return pf.feature(subfeatureTag);
                    return pf;
                }
                if ("multiphysics".equals(category)) {
                    if (!hasTag(comp.multiphysics().tags(), tag)) return null;
                    MultiphysicsCoupling mc = comp.multiphysics(tag);
                    if (featureTag != null && !featureTag.isEmpty()) {
                        throw new WorkflowFailure(
                            "API_UNSUPPORTED",
                            "inspect_node",
                            0,
                            "inspect",
                            tag,
                            "Nested multiphysics coupling subfeatures are not available in COMSOL 6.0.",
                            null
                        );
                    }
                    return mc;
                }
                if ("geom".equals(category)) {
                    if (!hasTag(comp.geom().tags(), tag)) return null;
                    GeomSequence g = comp.geom(tag);
                    if (featureTag == null || featureTag.isEmpty()) return g;
                    GeomFeature gf = g.feature(featureTag);
                    if (subfeatureTag != null && !subfeatureTag.isEmpty()) {
                        if ("WorkPlane".equals(gf.getType())) {
                            return gf.geom().feature(subfeatureTag);
                        }
                        return gf.feature(subfeatureTag);
                    }
                    return gf;
                }
                if ("mesh".equals(category)) {
                    if (!hasTag(comp.mesh().tags(), tag)) return null;
                    MeshSequence m = comp.mesh(tag);
                    if (featureTag == null || featureTag.isEmpty()) return m;
                    MeshFeature mf = m.feature(featureTag);
                    if (subfeatureTag != null && !subfeatureTag.isEmpty()) return mf.feature(subfeatureTag);
                    return mf;
                }
                return null;
            }
            if (isDualScopeCategory(category)) {
                Object owner = resolveDualScopeOwner(model, category, scopeMode, compTag, tag);
                if (owner == null) return null;
                boolean onComp = owner instanceof ModelNode;
                ModelNode comp = onComp ? (ModelNode) owner : null;
                if ("material".equals(category)) {
                    Material m = onComp ? comp.material(tag) : model.material(tag);
                    if (featureTag != null && !featureTag.isEmpty()) return m.propertyGroup(featureTag);
                    return m;
                }
                if ("selection".equals(category)) return onComp ? comp.selection(tag) : model.selection(tag);
                if ("coordSystem".equals(category)) return onComp ? comp.coordSystem(tag) : model.coordSystem(tag);
                if ("variable".equals(category)) return onComp ? comp.variable(tag) : model.variable(tag);
                if ("cpl".equals(category)) return onComp ? comp.cpl(tag) : model.cpl(tag);
                if ("pair".equals(category)) return onComp ? comp.pair(tag) : model.pair(tag);
                if ("common".equals(category)) {
                    CommonFeature cf = onComp ? comp.common(tag) : model.common(tag);
                    if (featureTag != null && !featureTag.isEmpty()) return cf.feature(featureTag);
                    return cf;
                }
                if ("probe".equals(category)) return onComp ? comp.probe(tag) : model.probe(tag);
                if ("massProp".equals(category)) return onComp ? comp.massProp().get(tag) : model.massProp().get(tag);
                if ("extraDim".equals(category)) return onComp ? comp.extraDim().get(tag) : model.extraDim().get(tag);
                if ("view".equals(category)) {
                    View vw = onComp ? comp.view(tag) : model.view(tag);
                    if ("camera".equals(featureTag)) return vw.camera();
                    if ("axis".equals(featureTag)) return vw.axis();
                    if ("light".equals(featureTag) && subfeatureTag != null) return vw.light(subfeatureTag);
                    if ("clip".equals(featureTag) && subfeatureTag != null) return vw.clip(subfeatureTag);
                    return vw;
                }
                if ("func".equals(category)) return onComp ? comp.func(tag) : model.func(tag);
                return null;
            }
            if (scopeMode == SCOPE_COMPONENT) {
                return null;
            }
            if ("component".equals(category)) {
                String targetComp = (tag == null || tag.isEmpty()) ? compTag : tag;
                return (targetComp != null && hasTag(model.component().tags(), targetComp)) ? model.component(targetComp) : null;
            }
            if ("file".equals(category)) {
                return hasTag(model.file().tags(), tag) ? model.file(tag) : null;
            }
            if ("nodeGroup".equals(category)) {
                return hasTag(model.nodeGroup().tags(), tag) ? model.nodeGroup(tag) : null;
            }
            if ("param".equals(category)) {
                if (tag == null || tag.isEmpty() || "default".equals(tag)) return model.param();
                return hasTag(model.param().group().tags(), tag) ? model.param(tag) : null;
            }
            if ("study".equals(category)) {
                if (!hasTag(model.study().tags(), tag)) return null;
                Study s = model.study(tag);
                if (featureTag == null || featureTag.isEmpty()) return s;
                return s.feature(featureTag);
            }
            if ("sol".equals(category)) {
                if (!hasTag(model.sol().tags(), tag)) return null;
                SolverSequence s = model.sol(tag);
                if (featureTag == null || featureTag.isEmpty()) return s;
                SolverFeature sf = s.feature(featureTag);
                if (subfeatureTag != null && !subfeatureTag.isEmpty()) return sf.feature(subfeatureTag);
                return sf;
            }
            if ("batch".equals(category)) {
                if (!hasTag(model.batch().tags(), tag)) return null;
                BatchFeature bf = model.batch(tag);
                if (featureTag != null && !featureTag.isEmpty()) return bf.feature(featureTag);
                return bf;
            }
            if ("solverEvent".equals(category)) {
                return hasTag(model.solverEvent().tags(), tag) ? model.solverEvent(tag) : null;
            }
            if ("dataset".equals(category)) {
                return hasTag(model.result().dataset().tags(), tag) ? model.result().dataset(tag) : null;
            }
            if ("numerical".equals(category)) {
                return hasTag(model.result().numerical().tags(), tag) ? model.result().numerical(tag) : null;
            }
            if ("table".equals(category)) {
                return hasTag(model.result().table().tags(), tag) ? model.result().table(tag) : null;
            }
            if ("evaluationGroup".equals(category)) {
                if (!hasTag(model.result().evaluationGroup().tags(), tag)) return null;
                EvaluationGroupFeature eg = model.result().evaluationGroup(tag);
                if (featureTag != null && !featureTag.isEmpty()) return eg.feature(featureTag);
                return eg;
            }
            if ("export".equals(category)) {
                return hasTag(model.result().export().tags(), tag) ? model.result().export(tag) : null;
            }
            if ("result".equals(category)) {
                if (!hasTag(model.result().tags(), tag)) return null;
                ResultFeature rf = model.result(tag);
                if (featureTag != null && !featureTag.isEmpty()) return rf.feature(featureTag);
                return rf;
            }
            if ("report".equals(category)) {
                if (!hasTag(model.result().report().tags(), tag)) return null;
                ReportFeature rf = model.result().report(tag);
                if (featureTag != null && !featureTag.isEmpty()) {
                    ReportFeature cf = rf.feature(featureTag);
                    if (subfeatureTag != null && !subfeatureTag.isEmpty()) return cf.feature(subfeatureTag);
                    return cf;
                }
                return rf;
            }
            if ("resultParam".equals(category)) {
                return model.result().param();
            }
            if ("thermodynamics".equals(category)) {
                if (!hasTag(model.thermodynamics().feature().tags(), tag)) return null;
                ThermodynamicsFeature tf = model.thermodynamics().feature(tag);
                if (featureTag != null && !featureTag.isEmpty()) {
                    ThermodynamicsFeature cf = tf.feature(featureTag);
                    if (subfeatureTag != null && !subfeatureTag.isEmpty()) return cf.feature(subfeatureTag);
                    return cf;
                }
                return tf;
            }
            if ("reduced".equals(category)) {
                return hasTag(model.reduced().tags(), tag) ? model.reduced(tag) : null;
            }
            if ("externalInterface".equals(category)) {
                return hasTag(model.externalInterface().tags(), tag) ? model.externalInterface(tag) : null;
            }
            if ("hist".equals(category)) {
                return model.hist();
            }
            if ("savePoint".equals(category)) {
                return hasTag(model.savePoint().tags(), tag) ? model.savePoint().get(tag) : null;
            }
            if ("methodCall".equals(category)) {
                return hasTag(model.methodCall().tags(), tag) ? model.methodCall(tag) : null;
            }
            if ("form".equals(category)) {
                return hasTag(model.form().tags(), tag) ? model.form(tag) : null;
            }
            if ("frame".equals(category)) {
                return hasTag(model.frame().tags(), tag) ? model.frame(tag) : null;
            }
            if ("shape".equals(category)) {
                return hasTag(model.shape().tags(), tag) ? model.shape(tag) : null;
            }
            if ("field".equals(category)) {
                return hasTag(model.field().tags(), tag) ? model.field(tag) : null;
            }
            if ("weak".equals(category)) {
                return hasTag(model.weak().tags(), tag) ? model.weak(tag) : null;
            }
            if ("constr".equals(category)) {
                return hasTag(model.constr().tags(), tag) ? model.constr(tag) : null;
            }
            if ("ode".equals(category)) {
                return hasTag(model.ode().tags(), tag) ? model.ode(tag) : null;
            }
            if ("init".equals(category)) {
                return hasTag(model.init().tags(), tag) ? model.init(tag) : null;
            }
            if ("coeff".equals(category)) {
                return hasTag(model.coeff().tags(), tag) ? model.coeff(tag) : null;
            }
            if ("intRule".equals(category)) {
                return hasTag(model.intRule().tags(), tag) ? model.intRule(tag) : null;
            }
            if ("elem".equals(category)) {
                return hasTag(model.elem().tags(), tag) ? model.elem(tag) : null;
            }
            if ("elementSet".equals(category)) {
                return hasTag(model.elementSet().tags(), tag) ? model.elementSet(tag) : null;
            }
            if ("bem".equals(category)) {
                return hasTag(model.bem().tags(), tag) ? model.bem(tag) : null;
            }
            if ("group".equals(category)) {
                return hasTag(model.group().tags(), tag) ? model.group(tag) : null;
            }
            if ("opt".equals(category)) {
                if (tag == null || tag.isEmpty()) return model.opt();
                if ("objective".equals(featureTag)) return model.opt().objective(tag);
                if ("bound".equals(featureTag)) return model.opt().bound(tag);
                if ("gconstr".equals(featureTag)) return model.opt().gconstr(tag);
                if ("scale".equals(featureTag)) return model.opt().scale(tag);
                if ("constr".equals(featureTag)) return model.opt().constr(tag);
                return model.opt();
            }
        } catch (WorkflowFailure wf) {
            throw wf;
        } catch (Throwable ignored) {
            return null;
        }
        return null;
    }

    private static Map<String, Object> inspectEntity(Object obj) {
        Map<String, Object> info = new LinkedHashMap<>();
        info.put("tag", invokeStr(obj, "tag"));
        info.put("type", invokeStr(obj, "getType"));
        info.put("label", invokeStr(obj, "label"));
        try {
            info.put("active", obj.getClass().getMethod("isActive").invoke(obj));
        } catch (Throwable ignored) {
            info.put("active", Boolean.TRUE);
        }

        if (obj instanceof Model) {
            Model m = (Model) obj;
            info.put("type", "Model");
            try { info.put("title", safeStr(m.title())); } catch (Throwable ignored) {}
            try { info.put("description", safeStr(m.description())); } catch (Throwable ignored) {}
            info.put("comments", safeStr(m.comments()));
            try { info.put("base_system", safeStr(m.baseSystem().tag())); } catch (Throwable ignored) {}
            Map<String, Object> collections = new LinkedHashMap<>();
            collections.put("component", Arrays.asList(m.component().tags()));
            collections.put("param_groups", Arrays.asList(m.param().group().tags()));
            collections.put("func", Arrays.asList(m.func().tags()));
            collections.put("selection", Arrays.asList(m.selection().tags()));
            collections.put("coordSystem", Arrays.asList(m.coordSystem().tags()));
            collections.put("variable", Arrays.asList(m.variable().tags()));
            collections.put("cpl", Arrays.asList(m.cpl().tags()));
            collections.put("pair", Arrays.asList(m.pair().tags()));
            collections.put("common", Arrays.asList(m.common().tags()));
            collections.put("probe", Arrays.asList(m.probe().tags()));
            collections.put("view", Arrays.asList(m.view().tags()));
            collections.put("material", Arrays.asList(m.material().tags()));
            collections.put("study", Arrays.asList(m.study().tags()));
            collections.put("sol", Arrays.asList(m.sol().tags()));
            collections.put("batch", Arrays.asList(m.batch().tags()));
            collections.put("solverEvent", Arrays.asList(m.solverEvent().tags()));
            collections.put("file", Arrays.asList(m.file().tags()));
            collections.put("nodeGroup", Arrays.asList(m.nodeGroup().tags()));
            collections.put("dataset", Arrays.asList(m.result().dataset().tags()));
            collections.put("numerical", Arrays.asList(m.result().numerical().tags()));
            collections.put("table", Arrays.asList(m.result().table().tags()));
            collections.put("evaluationGroup", Arrays.asList(m.result().evaluationGroup().tags()));
            collections.put("result", Arrays.asList(m.result().tags()));
            collections.put("export", Arrays.asList(m.result().export().tags()));
            try { collections.put("extraDim", Arrays.asList(m.extraDim().tags())); } catch (Throwable ignored) {}
            try { collections.put("massProp", Arrays.asList(m.massProp().tags())); } catch (Throwable ignored) {}
            try { collections.put("thermodynamics", Arrays.asList(m.thermodynamics().feature().tags())); } catch (Throwable ignored) {}
            try { collections.put("reduced", Arrays.asList(m.reduced().tags())); } catch (Throwable ignored) {}
            try { collections.put("externalInterface", Arrays.asList(m.externalInterface().tags())); } catch (Throwable ignored) {}
            try { collections.put("report", Arrays.asList(m.result().report().tags())); } catch (Throwable ignored) {}
            try { collections.put("savePoint", Arrays.asList(m.savePoint().tags())); } catch (Throwable ignored) {}
            try { collections.put("methodCall", Arrays.asList(m.methodCall().tags())); } catch (Throwable ignored) {}
            try { collections.put("form", Arrays.asList(m.form().tags())); } catch (Throwable ignored) {}
            try { collections.put("frame", Arrays.asList(m.frame().tags())); } catch (Throwable ignored) {}
            try { collections.put("shape", Arrays.asList(m.shape().tags())); } catch (Throwable ignored) {}
            try { collections.put("field", Arrays.asList(m.field().tags())); } catch (Throwable ignored) {}
            try { collections.put("weak", Arrays.asList(m.weak().tags())); } catch (Throwable ignored) {}
            try { collections.put("constr", Arrays.asList(m.constr().tags())); } catch (Throwable ignored) {}
            try { collections.put("ode", Arrays.asList(m.ode().tags())); } catch (Throwable ignored) {}
            try { collections.put("init", Arrays.asList(m.init().tags())); } catch (Throwable ignored) {}
            try { collections.put("coeff", Arrays.asList(m.coeff().tags())); } catch (Throwable ignored) {}
            try { collections.put("intRule", Arrays.asList(m.intRule().tags())); } catch (Throwable ignored) {}
            try { collections.put("elem", Arrays.asList(m.elem().tags())); } catch (Throwable ignored) {}
            try { collections.put("elementSet", Arrays.asList(m.elementSet().tags())); } catch (Throwable ignored) {}
            try { collections.put("bem", Arrays.asList(m.bem().tags())); } catch (Throwable ignored) {}
            try { collections.put("group", Arrays.asList(m.group().tags())); } catch (Throwable ignored) {}
            try { info.put("history_complete", Boolean.valueOf(m.hist().isComplete())); } catch (Throwable ignored) {}
            try { info.put("has_app", Boolean.valueOf(m.app() != null)); } catch (Throwable ignored) { info.put("has_app", Boolean.FALSE); }
            info.put("collections", collections);
        } else if (obj instanceof ModelNode) {
            ModelNode c = (ModelNode) obj;
            info.put("comments", safeStr(c.comments()));
            try { info.put("base_system", safeStr(c.baseSystem().tag())); } catch (Throwable ignored) {}
            Map<String, Object> collections = new LinkedHashMap<>();
            collections.put("geom", Arrays.asList(c.geom().tags()));
            collections.put("mesh", Arrays.asList(c.mesh().tags()));
            collections.put("physics", Arrays.asList(c.physics().tags()));
            collections.put("multiphysics", Arrays.asList(c.multiphysics().tags()));
            collections.put("material", Arrays.asList(c.material().tags()));
            collections.put("selection", Arrays.asList(c.selection().tags()));
            collections.put("cpl", Arrays.asList(c.cpl().tags()));
            collections.put("coordSystem", Arrays.asList(c.coordSystem().tags()));
            collections.put("variable", Arrays.asList(c.variable().tags()));
            collections.put("pair", Arrays.asList(c.pair().tags()));
            collections.put("common", Arrays.asList(c.common().tags()));
            collections.put("probe", Arrays.asList(c.probe().tags()));
            try { collections.put("massProp", Arrays.asList(c.massProp().tags())); } catch (Throwable ignored) {}
            try { collections.put("extraDim", Arrays.asList(c.extraDim().tags())); } catch (Throwable ignored) {}
            collections.put("view", Arrays.asList(c.view().tags()));
            collections.put("func", Arrays.asList(c.func().tags()));
            info.put("collections", collections);
        } else if (obj instanceof ModelParam) {
            ModelParam p = (ModelParam) obj;
            info.put("type", "ModelParam");
            Map<String, Object> entries = new LinkedHashMap<>();
            for (String v : p.varnames()) {
                Map<String, Object> row = new LinkedHashMap<>();
                row.put("expr", safeStr(p.get(v)));
                row.put("descr", safeStr(p.descr(v)));
                entries.put(v, row);
            }
            info.put("variables", entries);
        } else if (obj instanceof ModelParamGroup) {
            ModelParamGroup pg = (ModelParamGroup) obj;
            info.put("type", "ModelParamGroup");
            Map<String, Object> entries = new LinkedHashMap<>();
            for (String v : pg.varnames()) {
                Map<String, Object> row = new LinkedHashMap<>();
                row.put("expr", safeStr(pg.get(v)));
                row.put("descr", safeStr(pg.descr(v)));
                entries.put(v, row);
            }
            info.put("variables", entries);
        } else if (obj instanceof Expr) {
            Expr ex = (Expr) obj;
            info.put("type", "Expr");
            Map<String, Object> entries = new LinkedHashMap<>();
            for (String v : ex.varnames()) {
                Map<String, Object> row = new LinkedHashMap<>();
                row.put("expr", safeStr(ex.get(v)));
                row.put("descr", safeStr(ex.descr(v)));
                entries.put(v, row);
            }
            info.put("variables", entries);
        } else if (obj instanceof Pair) {
            Pair pr = (Pair) obj;
            info.put("type", safeStr(pr.type()));
            info.put("pair_name", safeStr(pr.pairName()));
            info.put("src_frame", safeStr(pr.srcFrame()));
            info.put("dst_frame", safeStr(pr.dstFrame()));
            try { info.put("source_entities", readSelectionEntities(pr.source())); } catch (Throwable ignored) {}
            try { info.put("destination_entities", readSelectionEntities(pr.destination())); } catch (Throwable ignored) {}
        } else if (obj instanceof PhysicsField) {
            PhysicsField pf = (PhysicsField) obj;
            info.put("type", "PhysicsField");
            info.put("field", safeStr(pf.field()));
            try { info.put("fieldname", Arrays.asList(pf.fieldname())); } catch (Throwable ignored) {}
            try { info.put("component", Arrays.asList(pf.component())); } catch (Throwable ignored) {}
        } else if (obj instanceof TableFeature) {
            TableFeature tf = (TableFeature) obj;
            try { info.put("headers", Arrays.asList(tf.getColumnHeaders())); } catch (Throwable ignored) {}
            int nrows = tf.getNRows();
            info.put("n_rows", Integer.valueOf(nrows));
            try {
                String[][] rows = tf.getTableData(true);
                if (rows != null && rows.length > 50) {
                    info.put("table_data", Arrays.asList(rows).subList(0, 50));
                } else {
                    info.put("table_data", rows);
                }
            } catch (Throwable ignored) {}
        } else if (obj instanceof EvaluationGroupFeature) {
            EvaluationGroupFeature eg = (EvaluationGroupFeature) obj;
            try { info.put("headers", Arrays.asList(eg.getColumnHeaders())); } catch (Throwable ignored) {}
            int nrows = eg.getNRows();
            info.put("n_rows", Integer.valueOf(nrows));
            try {
                String[][] rows = eg.getTableData(true);
                if (rows != null && rows.length > 50) {
                    info.put("table_data", Arrays.asList(rows).subList(0, 50));
                } else {
                    info.put("table_data", rows);
                }
            } catch (Throwable ignored) {}
        } else if (obj instanceof FileResource) {
            FileResource fr = (FileResource) obj;
            info.put("type", "FileResource");
            info.put("resource", safeStr(fr.resource()));
            info.put("archive", safeStr(fr.archive()));
        } else if (obj instanceof NodeGroup) {
            NodeGroup ng = (NodeGroup) obj;
            info.put("members", Arrays.asList(ng.members()));
        } else if (obj instanceof ReducedModel) {
            ReducedModel rm = (ReducedModel) obj;
            try { info.put("controls", Arrays.asList(rm.getControls())); } catch (Throwable ignored) {}
            try { info.put("outputs", Arrays.asList(rm.getOutputs())); } catch (Throwable ignored) {}
            try { info.put("parameters", Arrays.asList(rm.getParameters())); } catch (Throwable ignored) {}
            try { info.put("matrices", Arrays.asList(rm.getMatrices())); } catch (Throwable ignored) {}
            try { info.put("vectors", Arrays.asList(rm.getVectors())); } catch (Throwable ignored) {}
        } else if (obj instanceof History) {
            History h = (History) obj;
            info.put("type", "History");
            info.put("is_complete", Boolean.valueOf(h.isComplete()));
        } else if (obj instanceof MethodCallFeature) {
            MethodCallFeature mc = (MethodCallFeature) obj;
            info.put("method_name", safeStr(mc.methodName()));
            try { info.put("input_names", Arrays.asList(mc.inputNames())); } catch (Throwable ignored) {}
        } else if (obj instanceof Frame) {
            Frame fr = (Frame) obj;
            info.put("type", "Frame");
            try { info.put("coord", Arrays.asList(fr.coord())); } catch (Throwable ignored) {}
            try { info.put("geom", safeStr(fr.geom())); } catch (Throwable ignored) {}
        } else if (obj instanceof Weak) {
            Weak wk = (Weak) obj;
            info.put("type", "Weak");
            try { info.put("weak", Arrays.asList(wk.weak())); } catch (Throwable ignored) {}
            try { info.put("condition", safeStr(wk.condition())); } catch (Throwable ignored) {}
            try { info.put("int_rule", Arrays.asList(wk.intRule())); } catch (Throwable ignored) {}
        } else if (obj instanceof Ode) {
            Ode od = (Ode) obj;
            try { info.put("state", Arrays.asList(od.state())); } catch (Throwable ignored) {}
            try { info.put("ode_type", safeStr(od.type())); } catch (Throwable ignored) {}
            try { info.put("value_type", safeStr(od.valueType())); } catch (Throwable ignored) {}
            try { info.put("weak", Arrays.asList(od.weak())); } catch (Throwable ignored) {}
        } else if (obj instanceof Field) {
            Field fd = (Field) obj;
            try { info.put("field", safeStr(fd.field())); } catch (Throwable ignored) {}
            try { info.put("fieldname", safeStr(fd.fieldname())); } catch (Throwable ignored) {}
            try { info.put("shape", Arrays.asList(fd.shape())); } catch (Throwable ignored) {}
            try { info.put("field_type", safeStr(fd.type())); } catch (Throwable ignored) {}
        } else if (obj instanceof Group) {
            Group gp = (Group) obj;
            try { info.put("identifier", safeStr(gp.identifier())); } catch (Throwable ignored) {}
            try { info.put("param_name", safeStr(gp.paramName())); } catch (Throwable ignored) {}
            try { info.put("group_type", safeStr(gp.type())); } catch (Throwable ignored) {}
        } else if (obj instanceof OptSequence) {
            OptSequence opt = (OptSequence) obj;
            info.put("type", "OptSequence");
            Map<String, Object> optColls = new LinkedHashMap<>();
            try { optColls.put("objective", Arrays.asList(opt.objective().tags())); } catch (Throwable ignored) {}
            try { optColls.put("bound", Arrays.asList(opt.bound().tags())); } catch (Throwable ignored) {}
            try { optColls.put("gconstr", Arrays.asList(opt.gconstr().tags())); } catch (Throwable ignored) {}
            try { optColls.put("scale", Arrays.asList(opt.scale().tags())); } catch (Throwable ignored) {}
            try { optColls.put("constr", Arrays.asList(opt.constr().tags())); } catch (Throwable ignored) {}
            info.put("collections", optColls);
        }

        Map<String, Object> propsMap = new LinkedHashMap<>();
        try {
            String[] props = (String[]) obj.getClass().getMethod("properties").invoke(obj);
            if (props != null) {
                Arrays.sort(props);
                for (String p : props) {
                    Map<String, Object> pmeta = new LinkedHashMap<>();
                    String vtype = "";
                    try {
                        vtype = String.valueOf(obj.getClass().getMethod("getValueType", String.class).invoke(obj, p));
                    } catch (Throwable ignored) {}
                    pmeta.put("value_type", vtype);
                    pmeta.put("value", readAnyPropertyValue(obj, p, vtype));
                    try {
                        String[] allowed = (String[]) obj.getClass().getMethod("getAllowedPropertyValues", String.class).invoke(obj, p);
                        if (allowed != null && allowed.length > 0) {
                            pmeta.put("allowed_values", Arrays.asList(allowed));
                        }
                    } catch (Throwable ignored) {}
                    propsMap.put(p, pmeta);
                }
            }
        } catch (Throwable ignored) {}
        info.put("properties", propsMap);

        Map<String, Object> selInfo = new LinkedHashMap<>();
        boolean hasSel = false;
        try {
            Object sel = obj.getClass().getMethod("selection").invoke(obj);
            if (sel != null) {
                hasSel = true;
                int[] ents = readSelectionEntities(sel);
                if (ents != null) {
                    selInfo.put("entities", ents);
                }
                try {
                    selInfo.put("named", sel.getClass().getMethod("named").invoke(sel));
                } catch (Throwable ignored) {}
            }
        } catch (Throwable ignored) {}
        selInfo.put("has_selection", Boolean.valueOf(hasSel));
        info.put("selection", selInfo);

        List<Map<String, Object>> children = new ArrayList<>();
        try {
            if (obj instanceof GeomFeature && "WorkPlane".equals(((GeomFeature) obj).getType())) {
                GeomSequence wpGeom = ((GeomFeature) obj).geom();
                String[] ftags = wpGeom.feature().tags();
                if (ftags != null) {
                    for (String ft : ftags) {
                        GeomFeature cf = wpGeom.feature(ft);
                        Map<String, Object> cmeta = new LinkedHashMap<>();
                        cmeta.put("tag", ft);
                        cmeta.put("type", safeStr(cf.getType()));
                        cmeta.put("label", safeStr(cf.label()));
                        children.add(cmeta);
                    }
                }
            } else {
                Object featList = obj.getClass().getMethod("feature").invoke(obj);
                String[] ftags = (String[]) featList.getClass().getMethod("tags").invoke(featList);
                if (ftags != null) {
                    for (String ft : ftags) {
                        Object cf = obj.getClass().getMethod("feature", String.class).invoke(obj, ft);
                        Map<String, Object> cmeta = new LinkedHashMap<>();
                        cmeta.put("tag", ft);
                        cmeta.put("type", invokeStr(cf, "getType"));
                        cmeta.put("label", invokeStr(cf, "label"));
                        children.add(cmeta);
                    }
                }
            }
        } catch (Throwable ignored) {}
        info.put("child_features", children);
        return info;
    }

    private static int[] readSelectionEntities(Object selObj) {
        if (selObj == null) return new int[0];
        if (selObj instanceof Selection) {
            Selection sel = (Selection) selObj;
            try {
                int[] ents = sel.entities();
                if (ents != null) return ents;
            } catch (Throwable ignored) {}
            try {
                int[] input = sel.inputEntities();
                if (input != null) return input;
            } catch (Throwable ignored) {}
            try {
                int dim = sel.inputDimension();
                if (dim >= 0) {
                    int[] ents = sel.entities(dim);
                    if (ents != null) return ents;
                }
            } catch (Throwable ignored) {}
            try {
                int[] dims = sel.dimension();
                if (dims != null && dims.length > 0) {
                    int[] ents = sel.entities(dims[0]);
                    if (ents != null) return ents;
                }
            } catch (Throwable ignored) {}
            return new int[0];
        }
        try {
            return (int[]) selObj.getClass().getMethod("entities").invoke(selObj);
        } catch (Throwable ignored) {}
        try {
            return (int[]) selObj.getClass().getMethod("inputEntities").invoke(selObj);
        } catch (Throwable ignored) {}
        return new int[0];
    }

    private static Object readAnyPropertyValue(Object obj, String name, String vtype) {
        if ("Selection".equals(vtype)) {
            try {
                Object sel = obj.getClass().getMethod("selection", String.class).invoke(obj, name);
                return readSelectionEntities(sel);
            } catch (Throwable ignored) {
                return null;
            }
        }
        List<String> getters = new ArrayList<>();
        if (vtype != null && !vtype.isEmpty()) getters.add("get" + vtype);
        Collections.addAll(
            getters,
            "getString", "getDouble", "getInt", "getBoolean",
            "getStringArray", "getDoubleArray", "getIntArray", "getBooleanArray",
            "getStringMatrix", "getDoubleMatrix", "getIntMatrix", "getBooleanMatrix"
        );
        for (String g : getters) {
            try {
                return obj.getClass().getMethod(g, String.class).invoke(obj, name);
            } catch (Throwable ignored) {}
        }
        return null;
    }

    private static String invokeStr(Object obj, String method) {
        if (obj == null) return "";
        try {
            Object res = obj.getClass().getMethod(method).invoke(obj);
            return res != null ? res.toString() : "";
        } catch (Throwable ignored) {
            return "";
        }
    }

    // -----------------------------------------------------------------------
    // 5. eval-expressions
    // -----------------------------------------------------------------------

    @SuppressWarnings("unchecked")
    public static void handleEvalExpressions(String modelPath, String evalSpecArg) {
        try {
            Object parsed = decodeJsonAny(evalSpecArg);
            String defaultDataset = "dset1";
            List<Map<String, Object>> evals;
            if (parsed instanceof Map) {
                Map<String, Object> m = (Map<String, Object>) parsed;
                defaultDataset = asString(m.get("dataset_tag"), "dset1");
                if (m.get("evaluations") != null) {
                    evals = asListOfMaps(m.get("evaluations"));
                } else {
                    evals = Collections.singletonList(m);
                }
            } else if (parsed instanceof List) {
                evals = asListOfMaps(parsed);
            } else {
                throw new IllegalArgumentException("eval-expressions expects a JSON object or array");
            }

            Model model;
            try {
                ModelUtil.clear();
                model = ModelUtil.loadCopy("Model", modelPath);
            } catch (Throwable loadErr) {
                String msg = loadErr.getMessage() != null ? loadErr.getMessage() : "";
                String lower = msg.toLowerCase(Locale.ROOT);
                if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                    ComsolBridge60.outputError("MODEL_NOT_FOUND", "Model file not found: " + modelPath, ComsolBridge60.getStackTrace(loadErr));
                } else {
                    ComsolBridge60.outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, ComsolBridge60.getStackTrace(loadErr));
                }
                return;
            }

            List<Map<String, Object>> outResults = new ArrayList<>();
            for (int i = 0; i < evals.size(); i++) {
                Map<String, Object> spec = evals.get(i);
                String type = asString(spec.get("type"), "EvalGlobal");
                String dsetTag = asString(spec.get("dataset_tag"), defaultDataset);
                String[] exprs = toStringArray(spec.get("expressions"));
                if (exprs == null || exprs.length == 0) {
                    throw new IllegalArgumentException("Evaluation entry " + i + " requires non-empty 'expressions'");
                }
                String tmpTag = model.result().numerical().uniquetag("tmp_eval_" + i);
                NumericalFeature nf = model.result().numerical().create(tmpTag, type);
                try {
                    nf.set("data", dsetTag);
                    Map<String, Object> selSpec = asMapOrNull(spec.get("selection"));
                    if (selSpec != null) {
                        applySelection(nf.selection(), selSpec, null);
                    }
                    nf.set("expr", exprs);
                    applyProperties(nf, asMap(spec.get("properties")));
                    Map<String, Object> item = readNumericalFeature(nf, dsetTag, exprs);
                    String userTag = asStringOrNull(spec.get("tag"));
                    if (userTag != null) item.put("tag", userTag);
                    outResults.add(item);
                } finally {
                    try { model.result().numerical().remove(tmpTag); } catch (Throwable ignored) {}
                }
            }

            Map<String, Object> out = new LinkedHashMap<>();
            out.put("status", "SUCCESS");
            out.put("operation", "eval_expressions");
            out.put("model_path", modelPath);
            out.put("results", outResults);
            ComsolBridge60.emitResult(toJson(out));
        } catch (IllegalArgumentException e) {
            ComsolBridge60.outputError("INVALID_PARAMETER", "Invalid eval-expressions spec: " + e.getMessage(), ComsolBridge60.getStackTrace(e));
        } catch (Throwable t) {
            ComsolBridge60.outputError("SOLVER_FAILED", "eval-expressions failed: " + t.getMessage(), ComsolBridge60.getStackTrace(t));
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    // -----------------------------------------------------------------------
    // 6. export-to-java (UTF-8 with fallback charset decoding for zh_CN COMSOL 6.0)
    // -----------------------------------------------------------------------

    private static String decodeExportedJavaText(byte[] rawBytes) {
        try {
            return StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(rawBytes))
                .toString();
        } catch (CharacterCodingException ignored) {
            try {
                return Charset.defaultCharset().newDecoder()
                    .onMalformedInput(CodingErrorAction.REPLACE)
                    .onUnmappableCharacter(CodingErrorAction.REPLACE)
                    .decode(ByteBuffer.wrap(rawBytes))
                    .toString();
            } catch (Throwable fallbackErr) {
                return new String(rawBytes, StandardCharsets.UTF_8);
            }
        } catch (Throwable ignored) {
            return new String(rawBytes, StandardCharsets.UTF_8);
        }
    }

    public static void handleExportToJava(String modelPath, String outputJavaPath) {
        try {
            Model model;
            try {
                ModelUtil.clear();
                model = ModelUtil.loadCopy("Model", modelPath);
            } catch (Throwable loadErr) {
                String msg = loadErr.getMessage() != null ? loadErr.getMessage() : "";
                String lower = msg.toLowerCase(Locale.ROOT);
                if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                    ComsolBridge60.outputError("MODEL_NOT_FOUND", "Model file not found: " + modelPath, ComsolBridge60.getStackTrace(loadErr));
                } else {
                    ComsolBridge60.outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, ComsolBridge60.getStackTrace(loadErr));
                }
                return;
            }

            model.save(outputJavaPath, "java");

            byte[] rawBytes = Files.readAllBytes(Paths.get(outputJavaPath));
            String text = decodeExportedJavaText(rawBytes);
            String[] splitLines = text.split("\\r?\\n", -1);
            int lineCount = splitLines.length;
            if (lineCount > 0 && splitLines[lineCount - 1].isEmpty()) {
                lineCount--;
            }
            int previewCount = Math.min(40, lineCount);
            List<String> preview = new ArrayList<>();
            for (int i = 0; i < previewCount; i++) {
                preview.add(splitLines[i]);
            }

            Map<String, Object> out = new LinkedHashMap<>();
            out.put("status", "SUCCESS");
            out.put("operation", "export_to_java");
            out.put("model_path", modelPath);
            out.put("output_java_path", outputJavaPath);
            out.put("line_count", Integer.valueOf(lineCount));
            out.put("byte_size", Long.valueOf((long) rawBytes.length));
            out.put("preview_lines", preview);
            ComsolBridge60.emitResult(toJson(out));
        } catch (Throwable t) {
            ComsolBridge60.outputError("MODEL_VALIDATION_FAILED", "export-to-java failed: " + t.getMessage(), ComsolBridge60.getStackTrace(t));
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    // -----------------------------------------------------------------------
    // 7. export-image (dispatched via ComsolStandalone60 GRAPHICS_COMMANDS)
    // -----------------------------------------------------------------------

    public static void handleExportImage(String modelPath, String imageSpecArg) {
        try {
            Map<String, Object> spec = decodeJsonObject(imageSpecArg);
            String plotTag = asString(spec.get("plot_tag"), "");
            String outputImagePath = asString(spec.get("output_image_path"), "");
            int width = asInt(spec.get("width"), 1200);
            int height = asInt(spec.get("height"), 800);
            Object solnumObj = spec.get("solnum");
            if (plotTag.isEmpty() || outputImagePath.isEmpty()) {
                ComsolBridge60.outputError("INVALID_PARAMETER", "export-image requires 'plot_tag' and 'output_image_path'", "");
                return;
            }
            if (width <= 0 || height <= 0) {
                ComsolBridge60.outputError("INVALID_PARAMETER", "Image width and height must be positive integers", "");
                return;
            }

            Model model;
            try {
                ModelUtil.clear();
                model = ModelUtil.loadCopy("Model", modelPath);
            } catch (Throwable loadErr) {
                String msg = loadErr.getMessage() != null ? loadErr.getMessage() : "";
                String lower = msg.toLowerCase(Locale.ROOT);
                if (lower.contains("not found") || lower.contains("no such file") || lower.contains("cannot find")) {
                    ComsolBridge60.outputError("MODEL_NOT_FOUND", "Model file not found: " + modelPath, ComsolBridge60.getStackTrace(loadErr));
                } else {
                    ComsolBridge60.outputError("COMSOL_CONNECTION_FAILED", "Failed to load model: " + msg, ComsolBridge60.getStackTrace(loadErr));
                }
                return;
            }

            if (!hasTag(model.result().tags(), plotTag)) {
                ComsolBridge60.outputError("NODE_NOT_FOUND", "Plot group '" + plotTag + "' not found in model results", "Available: " + Arrays.toString(model.result().tags()));
                return;
            }

            ResultFeature pg = model.result(plotTag);
            if (solnumObj != null && pg.hasProperty("solnum")) {
                pg.set("solnum", String.valueOf(solnumObj));
            }

            String expTag = model.result().export().uniquetag("tmp_img_exp");
            ExportFeature expImg = model.result().export().create(expTag, "Image");
            try {
                expImg.set("plotgroup", plotTag);
                expImg.set("pngfilename", outputImagePath);
                expImg.set("size", "manualweb");
                expImg.set("unit", "px");
                expImg.set("webwidth", String.valueOf(width));
                expImg.set("webheight", String.valueOf(height));
                applyProperties(expImg, asMap(spec.get("options")));
                expImg.run();
            } finally {
                try { model.result().export().remove(expTag); } catch (Throwable ignored) {}
            }

            File outFile = new File(outputImagePath);
            if (!outFile.isFile() || outFile.length() == 0) {
                ComsolBridge60.outputError("MODEL_VALIDATION_FAILED", "Image export completed without writing output file: " + outputImagePath, "");
                return;
            }

            Map<String, Object> out = new LinkedHashMap<>();
            out.put("status", "SUCCESS");
            out.put("operation", "export_image");
            out.put("model_path", modelPath);
            out.put("plot_tag", plotTag);
            out.put("output_image_path", outputImagePath);
            out.put("width", Integer.valueOf(width));
            out.put("height", Integer.valueOf(height));
            out.put("byte_size", Long.valueOf(outFile.length()));
            ComsolBridge60.emitResult(toJson(out));
        } catch (IllegalArgumentException e) {
            ComsolBridge60.outputError("INVALID_PARAMETER", "Invalid export-image spec: " + e.getMessage(), ComsolBridge60.getStackTrace(e));
        } catch (Throwable t) {
            ComsolBridge60.outputError("SOLVER_FAILED", "export-image failed: " + t.getMessage(), ComsolBridge60.getStackTrace(t));
        } finally {
            try { ModelUtil.clear(); } catch (Throwable ignored) {}
        }
    }

    // -----------------------------------------------------------------------
    // Generic property & selection helpers
    // -----------------------------------------------------------------------

    private static void applySelection(Object selObj, Map<String, Object> spec, String fallbackGeomTag) {
        if (selObj == null || spec == null) return;
        String mode = asString(spec.get("mode"), "entities").toLowerCase(Locale.ROOT);
        String geomTag = asStringOrNull(spec.get("geom_tag"));
        if (geomTag == null || geomTag.isEmpty()) geomTag = fallbackGeomTag;
        Integer entityDim = asIntOrNull(spec.get("entity_dim"));

        if (selObj instanceof Selection) {
            Selection sel = (Selection) selObj;
            if (geomTag != null && !geomTag.isEmpty() && entityDim != null) {
                sel.geom(geomTag, entityDim.intValue());
            } else if (entityDim != null) {
                sel.geom(entityDim.intValue());
            }
            if ("all".equals(mode)) {
                sel.all();
            } else if ("global".equals(mode)) {
                sel.global();
            } else if ("named".equals(mode)) {
                String named = asString(spec.get("named"), "");
                if (named.isEmpty()) throw new IllegalArgumentException("Selection mode 'named' requires 'named' tag");
                if (sel instanceof LocalSelection) {
                    ((LocalSelection) sel).named(named);
                }
            } else {
                int[] entities = toIntArray(spec.get("entities"));
                if (entities != null) {
                    sel.set(entities);
                }
            }
        } else if (selObj instanceof LocalSelection) {
            LocalSelection lsel = (LocalSelection) selObj;
            if ("named".equals(mode)) {
                String named = asString(spec.get("named"), "");
                lsel.named(named);
            }
        }
    }

    private static void applyProperties(PropFeature feat, Map<String, Object> props) {
        if (feat == null || props == null || props.isEmpty()) return;
        for (Map.Entry<String, Object> entry : props.entrySet()) {
            setSingleProp(feat, entry.getKey(), entry.getValue());
        }
    }

    private static void setSingleProp(PropFeature feat, String key, Object val) {
        if (val == null) return;
        if ("label".equals(key) && !feat.hasProperty("label")) {
            feat.label(String.valueOf(val));
            return;
        }
        if ("active".equals(key) && !feat.hasProperty("active") && val instanceof Boolean) {
            feat.active(((Boolean) val).booleanValue());
            return;
        }
        String vtype = "";
        try {
            vtype = feat.getValueType(key);
        } catch (Throwable ignored) {}

        if (val instanceof Boolean) {
            boolean b = ((Boolean) val).booleanValue();
            if ("String".equals(vtype)) {
                feat.set(key, b ? "on" : "off");
            } else {
                feat.set(key, b);
            }
            return;
        }
        if (val instanceof Number) {
            Number num = (Number) val;
            if ("String".equals(vtype)) {
                feat.set(key, String.valueOf(val));
            } else if ("Int".equals(vtype)) {
                feat.set(key, num.intValue());
            } else if ("Double".equals(vtype)) {
                feat.set(key, num.doubleValue());
            } else if (val instanceof Long) {
                try {
                    feat.set(key, num.intValue());
                } catch (Throwable ignored) {
                    try {
                        feat.set(key, num.doubleValue());
                    } catch (Throwable ignored2) {
                        feat.set(key, String.valueOf(val));
                    }
                }
            } else {
                try {
                    feat.set(key, num.doubleValue());
                } catch (Throwable ignored) {
                    feat.set(key, String.valueOf(val));
                }
            }
            return;
        }
        if (val instanceof String) {
            feat.set(key, (String) val);
            return;
        }
        if (val instanceof List) {
            List<?> list = (List<?>) val;
            if (!list.isEmpty() && list.get(0) instanceof List) {
                applyMatrixProp(feat, key, list, vtype);
            } else {
                applyArrayProp(feat, key, list, vtype);
            }
            return;
        }
        feat.set(key, String.valueOf(val));
    }

    private static void applyArrayProp(PropFeature feat, String key, List<?> list, String vtype) {
        if ("StringArray".equals(vtype)) {
            feat.set(key, toStringArray(list));
            return;
        }
        if ("IntArray".equals(vtype)) {
            feat.set(key, toIntArray(list));
            return;
        }
        if ("DoubleArray".equals(vtype)) {
            feat.set(key, toDoubleArray(list));
            return;
        }
        if ("BooleanArray".equals(vtype)) {
            feat.set(key, toBooleanArray(list));
            return;
        }
        boolean allBool = !list.isEmpty();
        boolean allInt = !list.isEmpty();
        boolean allNum = !list.isEmpty();
        for (Object item : list) {
            if (!(item instanceof Boolean)) allBool = false;
            if (!(item instanceof Long || item instanceof Integer)) allInt = false;
            if (!(item instanceof Number)) allNum = false;
        }
        if (allBool) {
            feat.set(key, toBooleanArray(list));
        } else if (allInt) {
            try {
                feat.set(key, toIntArray(list));
            } catch (Throwable ignored) {
                try {
                    feat.set(key, toDoubleArray(list));
                } catch (Throwable ignored2) {
                    feat.set(key, toStringArray(list));
                }
            }
        } else if (allNum) {
            try {
                feat.set(key, toDoubleArray(list));
            } catch (Throwable ignored) {
                feat.set(key, toStringArray(list));
            }
        } else {
            feat.set(key, toStringArray(list));
        }
    }

    private static void applyMatrixProp(PropFeature feat, String key, List<?> rows, String vtype) {
        int r = rows.size();
        if ("DoubleMatrix".equals(vtype)) {
            double[][] m = new double[r][];
            for (int i = 0; i < r; i++) m[i] = toDoubleArray(rows.get(i));
            feat.set(key, m);
            return;
        }
        if ("IntMatrix".equals(vtype)) {
            int[][] m = new int[r][];
            for (int i = 0; i < r; i++) m[i] = toIntArray(rows.get(i));
            feat.set(key, m);
            return;
        }
        String[][] m = new String[r][];
        for (int i = 0; i < r; i++) m[i] = toStringArray(rows.get(i));
        feat.set(key, m);
    }

    private static void applyMaterialModelProperties(MaterialModel mm, Map<String, Object> props) {
        if (mm == null || props == null || props.isEmpty()) return;
        for (Map.Entry<String, Object> entry : props.entrySet()) {
            String key = entry.getKey();
            Object val = entry.getValue();
            if (val == null) continue;
            if ("label".equals(key)) {
                mm.label(String.valueOf(val));
                continue;
            }
            if ("active".equals(key) && val instanceof Boolean) {
                mm.active(((Boolean) val).booleanValue());
                continue;
            }
            String vtype = "";
            try {
                vtype = mm.getValueType(key);
            } catch (Throwable ignored) {}
            if (val instanceof String) {
                mm.set(key, (String) val);
            } else if (val instanceof Boolean) {
                mm.set(key, ((Boolean) val).booleanValue() ? "on" : "off");
            } else if (val instanceof Number) {
                if ("String".equals(vtype)) {
                    mm.set(key, String.valueOf(val));
                } else {
                    try {
                        mm.set(key, ((Number) val).doubleValue());
                    } catch (Throwable ignored) {
                        mm.set(key, String.valueOf(val));
                    }
                }
            } else if (val instanceof List) {
                List<?> list = (List<?>) val;
                if ("DoubleArray".equals(vtype)) {
                    mm.set(key, toDoubleArray(list));
                } else if ("StringArray".equals(vtype)) {
                    mm.set(key, toStringArray(list));
                } else {
                    boolean allNum = !list.isEmpty();
                    for (Object x : list) {
                        if (!(x instanceof Number)) allNum = false;
                    }
                    if (allNum) {
                        try {
                            mm.set(key, toDoubleArray(list));
                        } catch (Throwable ignored) {
                            mm.set(key, toStringArray(list));
                        }
                    } else {
                        mm.set(key, toStringArray(list));
                    }
                }
            } else {
                mm.set(key, String.valueOf(val));
            }
        }
    }

    private static void applyPhysicsPropProperties(PhysicsProp pp, Map<String, Object> props) {
        if (pp == null || props == null || props.isEmpty()) return;
        for (Map.Entry<String, Object> entry : props.entrySet()) {
            String key = entry.getKey();
            Object val = entry.getValue();
            if (val == null) continue;
            if ("label".equals(key) && !pp.hasProperty("label")) {
                pp.label(String.valueOf(val));
                continue;
            }
            if ("active".equals(key) && val instanceof Boolean && !pp.hasProperty("active")) {
                pp.active(((Boolean) val).booleanValue());
                continue;
            }
            String vtype = "";
            try {
                vtype = pp.getValueType(key);
            } catch (Throwable ignored) {}
            if (val instanceof String) {
                pp.set(key, (String) val);
            } else if (val instanceof Boolean) {
                boolean b = ((Boolean) val).booleanValue();
                if ("String".equals(vtype)) {
                    pp.set(key, b ? "on" : "off");
                } else {
                    pp.set(key, b);
                }
            } else if (val instanceof Number) {
                Number num = (Number) val;
                if ("String".equals(vtype)) {
                    pp.set(key, String.valueOf(val));
                } else if ("Int".equals(vtype)) {
                    pp.set(key, num.intValue());
                } else if ("Double".equals(vtype)) {
                    pp.set(key, num.doubleValue());
                } else if (val instanceof Long || val instanceof Integer) {
                    try {
                        pp.set(key, num.intValue());
                    } catch (Throwable ignored) {
                        try {
                            pp.set(key, num.doubleValue());
                        } catch (Throwable ignored2) {
                            pp.set(key, String.valueOf(val));
                        }
                    }
                } else {
                    try {
                        pp.set(key, num.doubleValue());
                    } catch (Throwable ignored) {
                        pp.set(key, String.valueOf(val));
                    }
                }
            } else if (val instanceof List) {
                List<?> list = (List<?>) val;
                if (!list.isEmpty() && list.get(0) instanceof List) {
                    int r = list.size();
                    if ("DoubleMatrix".equals(vtype)) {
                        double[][] m = new double[r][];
                        for (int i = 0; i < r; i++) m[i] = toDoubleArray(list.get(i));
                        pp.set(key, m);
                    } else if ("IntMatrix".equals(vtype)) {
                        int[][] m = new int[r][];
                        for (int i = 0; i < r; i++) m[i] = toIntArray(list.get(i));
                        pp.set(key, m);
                    } else {
                        String[][] m = new String[r][];
                        for (int i = 0; i < r; i++) m[i] = toStringArray(list.get(i));
                        pp.set(key, m);
                    }
                } else if ("StringArray".equals(vtype)) {
                    pp.set(key, toStringArray(list));
                } else if ("IntArray".equals(vtype)) {
                    pp.set(key, toIntArray(list));
                } else if ("DoubleArray".equals(vtype)) {
                    pp.set(key, toDoubleArray(list));
                } else {
                    boolean allInt = !list.isEmpty();
                    boolean allNum = !list.isEmpty();
                    for (Object x : list) {
                        if (!(x instanceof Long || x instanceof Integer)) allInt = false;
                        if (!(x instanceof Number)) allNum = false;
                    }
                    if (allInt) {
                        try {
                            pp.set(key, toIntArray(list));
                        } catch (Throwable ignored) {
                            try {
                                pp.set(key, toDoubleArray(list));
                            } catch (Throwable ignored2) {
                                pp.set(key, toStringArray(list));
                            }
                        }
                    } else if (allNum) {
                        try {
                            pp.set(key, toDoubleArray(list));
                        } catch (Throwable ignored) {
                            pp.set(key, toStringArray(list));
                        }
                    } else {
                        pp.set(key, toStringArray(list));
                    }
                }
            } else {
                pp.set(key, String.valueOf(val));
            }
        }
    }

    private static void applyParamEntityProperties(ParameterEntity entity, Map<String, Object> props) {
        if (entity == null || props == null || props.isEmpty()) return;
        for (Map.Entry<String, Object> entry : props.entrySet()) {
            String key = entry.getKey();
            Object val = entry.getValue();
            if (val == null) continue;
            if ("label".equals(key) && entity instanceof ModelEntity && !entity.hasProperty("label")) {
                ((ModelEntity) entity).label(String.valueOf(val));
                continue;
            }
            if ("active".equals(key) && entity instanceof ModelEntity && val instanceof Boolean && !entity.hasProperty("active")) {
                ((ModelEntity) entity).active(((Boolean) val).booleanValue());
                continue;
            }
            String vtype = "";
            try {
                vtype = entity.getValueType(key);
            } catch (Throwable ignored) {}
            if (val instanceof String) {
                entity.set(key, (String) val);
            } else if (val instanceof Boolean) {
                boolean b = ((Boolean) val).booleanValue();
                if ("String".equals(vtype)) {
                    entity.set(key, b ? "on" : "off");
                } else {
                    entity.set(key, b);
                }
            } else if (val instanceof Number) {
                Number num = (Number) val;
                if ("String".equals(vtype)) {
                    entity.set(key, String.valueOf(val));
                } else if ("Int".equals(vtype)) {
                    entity.set(key, num.intValue());
                } else if ("Double".equals(vtype)) {
                    entity.set(key, num.doubleValue());
                } else if (val instanceof Long || val instanceof Integer) {
                    try {
                        entity.set(key, num.intValue());
                    } catch (Throwable ignored) {
                        try {
                            entity.set(key, num.doubleValue());
                        } catch (Throwable ignored2) {
                            entity.set(key, String.valueOf(val));
                        }
                    }
                } else {
                    try {
                        entity.set(key, num.doubleValue());
                    } catch (Throwable ignored) {
                        entity.set(key, String.valueOf(val));
                    }
                }
            } else if (val instanceof List) {
                List<?> list = (List<?>) val;
                if (!list.isEmpty() && list.get(0) instanceof List) {
                    int r = list.size();
                    if ("DoubleMatrix".equals(vtype)) {
                        double[][] m = new double[r][];
                        for (int i = 0; i < r; i++) m[i] = toDoubleArray(list.get(i));
                        entity.set(key, m);
                    } else if ("IntMatrix".equals(vtype)) {
                        int[][] m = new int[r][];
                        for (int i = 0; i < r; i++) m[i] = toIntArray(list.get(i));
                        entity.set(key, m);
                    } else {
                        String[][] m = new String[r][];
                        for (int i = 0; i < r; i++) m[i] = toStringArray(list.get(i));
                        entity.set(key, m);
                    }
                } else if ("StringArray".equals(vtype)) {
                    entity.set(key, toStringArray(list));
                } else if ("IntArray".equals(vtype)) {
                    entity.set(key, toIntArray(list));
                } else if ("DoubleArray".equals(vtype)) {
                    entity.set(key, toDoubleArray(list));
                } else {
                    boolean allInt = !list.isEmpty();
                    boolean allNum = !list.isEmpty();
                    for (Object x : list) {
                        if (!(x instanceof Long || x instanceof Integer)) allInt = false;
                        if (!(x instanceof Number)) allNum = false;
                    }
                    if (allInt) {
                        try {
                            entity.set(key, toIntArray(list));
                        } catch (Throwable ignored) {
                            try {
                                entity.set(key, toDoubleArray(list));
                            } catch (Throwable ignored2) {
                                entity.set(key, toStringArray(list));
                            }
                        }
                    } else if (allNum) {
                        try {
                            entity.set(key, toDoubleArray(list));
                        } catch (Throwable ignored) {
                            entity.set(key, toStringArray(list));
                        }
                    } else {
                        entity.set(key, toStringArray(list));
                    }
                }
            } else {
                entity.set(key, String.valueOf(val));
            }
        }
    }

    // -----------------------------------------------------------------------
    // Type coercion helpers
    // -----------------------------------------------------------------------

    private static String resolveStepCompTag(Map<String, Object> step, String defaultCompTag) {
        if (step.containsKey("comp_tag")) {
            Object raw = step.get("comp_tag");
            return raw == null ? "" : String.valueOf(raw).trim();
        }
        return defaultCompTag != null ? defaultCompTag : "";
    }

    private static String asString(Object o, String def) {
        if (o == null) return def;
        String s = String.valueOf(o);
        return s.isEmpty() ? def : s;
    }

    private static String asStringOrNull(Object o) {
        return o == null ? null : String.valueOf(o);
    }

    private static boolean asBoolean(Object o, boolean def) {
        if (o instanceof Boolean) return ((Boolean) o).booleanValue();
        if (o instanceof String) return Boolean.parseBoolean((String) o);
        return def;
    }

    private static int asInt(Object o, int def) {
        if (o instanceof Number) return ((Number) o).intValue();
        if (o instanceof String) return Integer.parseInt(((String) o).trim());
        return def;
    }

    private static Integer asIntOrNull(Object o) {
        if (o == null) return null;
        if (o instanceof Number) return Integer.valueOf(((Number) o).intValue());
        if (o instanceof String && !((String) o).trim().isEmpty()) {
            return Integer.valueOf(Integer.parseInt(((String) o).trim()));
        }
        return null;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> asMap(Object o) {
        if (o instanceof Map) return (Map<String, Object>) o;
        return Collections.<String, Object>emptyMap();
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> asMapOrNull(Object o) {
        if (o instanceof Map) return (Map<String, Object>) o;
        return null;
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> asListOfMaps(Object o) {
        if (!(o instanceof List)) return Collections.<Map<String, Object>>emptyList();
        List<Map<String, Object>> out = new ArrayList<>();
        for (Object item : (List<?>) o) {
            if (item instanceof Map) {
                out.add((Map<String, Object>) item);
            }
        }
        return out;
    }

    private static String[] toStringArray(Object o) {
        if (!(o instanceof List)) return null;
        List<?> list = (List<?>) o;
        String[] arr = new String[list.size()];
        for (int i = 0; i < list.size(); i++) {
            arr[i] = list.get(i) != null ? String.valueOf(list.get(i)) : "";
        }
        return arr;
    }

    private static int[] toIntArray(Object o) {
        if (!(o instanceof List)) return null;
        List<?> list = (List<?>) o;
        int[] arr = new int[list.size()];
        for (int i = 0; i < list.size(); i++) {
            Object v = list.get(i);
            arr[i] = (v instanceof Number) ? ((Number) v).intValue() : Integer.parseInt(String.valueOf(v));
        }
        return arr;
    }

    private static double[] toDoubleArray(Object o) {
        if (!(o instanceof List)) return null;
        List<?> list = (List<?>) o;
        double[] arr = new double[list.size()];
        for (int i = 0; i < list.size(); i++) {
            Object v = list.get(i);
            arr[i] = (v instanceof Number) ? ((Number) v).doubleValue() : Double.parseDouble(String.valueOf(v));
        }
        return arr;
    }

    private static boolean[] toBooleanArray(Object o) {
        if (!(o instanceof List)) return null;
        List<?> list = (List<?>) o;
        boolean[] arr = new boolean[list.size()];
        for (int i = 0; i < list.size(); i++) {
            Object v = list.get(i);
            arr[i] = (v instanceof Boolean) ? ((Boolean) v).booleanValue() : Boolean.parseBoolean(String.valueOf(v));
        }
        return arr;
    }

    private static double safeFinite(double v) {
        return isFinite(v) ? v : 0.0;
    }
}
