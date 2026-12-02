import com.comsol.model.*;
import com.comsol.model.util.*;
import java.util.*;
import java.nio.*;
import java.security.*;

/** Native inspection and end-state continuation for re2m_mesh1_pilot; no study.run/runAll call. */
public class Re2mContinueNative {
  static final String SEED="codex_continuation_seed";
  static final String[][] TABLES={{"tbl2","probe_lift_avg.txt"},{"tbl_drag","probe_drag_avg.txt"},{"tbl_lift_int","probe_lift_int.txt"},{"tbl_drag_int","probe_drag_int.txt"}};
  static String q(String s) { if(s==null)return "null"; return "\""+s.replace("\\","\\\\").replace("\"","\\\"").replace("\r","\\r").replace("\n","\\n").replace("\t","\\t")+"\""; }
  static String json(Object o) {
    if(o==null)return "null";
    if(o instanceof Map){StringJoiner j=new StringJoiner(",","{","}");for(Object e0:((Map<?,?>)o).entrySet()){Map.Entry<?,?> e=(Map.Entry<?,?>)e0;j.add(q(e.getKey().toString())+":"+json(e.getValue()));}return j.toString();}
    if(o instanceof Collection){StringJoiner j=new StringJoiner(",","[","]");for(Object x:(Collection<?>)o)j.add(json(x));return j.toString();}
    if(o instanceof Number || o instanceof Boolean)return o.toString();return q(o.toString());
  }
  static Map<String,Object> map(Object... kv){Map<String,Object> m=new LinkedHashMap<>();for(int i=0;i<kv.length;i+=2)m.put(kv[i].toString(),kv[i+1]);return m;}
  static void emit(Map<String,Object> m){System.out.println("<<<JSON_START>>>");System.out.println(json(m));System.out.println("<<<JSON_END>>>");}
  static String hex(byte[] b){StringBuilder s=new StringBuilder();for(byte v:b)s.append(String.format(Locale.ROOT,"%02x",v&255));return s.toString();}
  static String vectorHash(double[] a,boolean requireFinite)throws Exception {
    MessageDigest d=MessageDigest.getInstance("SHA-256");ByteBuffer b=ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN);
    for(double v:a){if(requireFinite && !Double.isFinite(v))throw new IllegalStateException("Nonfinite source U");b.clear();b.putDouble(v);d.update(b.array());}return hex(d.digest());
  }
  static String mappingHash(SolverSequence sol)throws Exception {
    XmeshInfo m=sol.xmeshInfo();XmeshInfoDofs d=m.dofs();MessageDigest h=MessageDigest.getInstance("SHA-256");
    for(String s:m.fieldNames())h.update((s+"\n").getBytes("UTF-8"));
    for(String s:d.dofNames())h.update((s+"\n").getBytes("UTF-8"));
    for(int[] a:new int[][]{m.fieldNDofs(),d.nameInds(),d.solVectorInds(),d.geomNums()}){for(int x:a)h.update(ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt(x).array());h.update((byte)255);}
    for(double[] row:d.coords())h.update(vectorHash(row,false).getBytes("UTF-8"));return hex(h.digest());
  }
  static String prop(SolverFeature f,String k){try{return f.getString(k);}catch(Exception e){return null;}}
  static Map<String,Object> nonlinear(SolverFeature parent,String path,String override) {
    Map<String,Object> found=new LinkedHashMap<>();
    String value=prop(parent,"ntolfact");
    if(value!=null && !value.isEmpty()) {
      if(override!=null && !override.equals("preserve")){parent.set("ntolfact",override);value=parent.getString("ntolfact");if(Math.abs(Double.parseDouble(value)-Double.parseDouble(override))>1e-14)throw new IllegalStateException("Nonlinear factor readback mismatch");}
      found.put(path,value);
    }
    for(String tag:parent.feature().tags())found.putAll(nonlinear(parent.feature(tag),path+"/"+tag,override));
    return found;
  }
  static final class Tags { String sol,compile,vars,time,study,step; }
  static Tags discover(Model m) {
    Tags found=null;
    for(String stag:m.sol().tags()) {
      SolverSequence sol=m.sol(stag);String compile=null,vars=null;
      for(String tag:sol.feature().tags()) {
        SolverFeature f=sol.feature(tag);String type=f.getType();
        if(type.equals("StudyStep")){compile=tag;vars=null;}
        else if(type.equals("Variables"))vars=tag;
        else if(type.equals("Time")) {
          if(sol.isEmpty())continue;
          double[] times=sol.getPVals();if(times.length<2)continue;
          if(found!=null)throw new IllegalStateException("Ambiguous completed transient solution");
          if(compile==null || vars==null)throw new IllegalStateException("No explicit transient StudyStep/Variables before Time");
          Tags t=new Tags();t.sol=stag;t.compile=compile;t.vars=vars;t.time=tag;
          t.study=sol.feature(compile).getString("study");t.step=sol.feature(compile).getString("studystep");
          boolean inside=false;
          for(String z:sol.feature().tags()){if(z.equals(compile))inside=true;if(inside && !Arrays.asList(compile,vars,tag).contains(z))throw new IllegalStateException("Unexpected feature in transient-only subsequence: "+z);if(z.equals(tag))break;}
          if(!"Transient".equals(m.study(t.study).feature(t.step).getType()))throw new IllegalStateException("Study step is not Transient");found=t;
        }
      }
    }
    if(found==null)throw new IllegalStateException("No completed native transient solution");return found;
  }
  static Map<String,Object> snapshot(Model m,Tags t)throws Exception {
    SolverSequence sol=m.sol(t.sol);double[] p=sol.getPVals();
    for(int i=0;i<p.length;i++)if(!Double.isFinite(p[i]) || (i>0 && p[i]<=p[i-1]))throw new IllegalStateException("Nonfinite/nonmonotonic saved times");
    double[] u=sol.getU(p.length);String uhash=vectorHash(u,true);
    Map<String,Object> derivative;
    try{double[] ud=sol.getUDot(p.length);int nf=0;for(double d:ud)if(!Double.isFinite(d))nf++;derivative=map("available",true,"count",ud.length,"nonfinite",nf,"sha256",vectorHash(ud,false));}
    catch(Exception e){derivative=map("available",false,"reason",e.toString());}
    List<Object> tree=new ArrayList<>();for(String ft:sol.feature().tags())tree.add(map("tag",ft,"type",sol.feature(ft).getType()));
    SolverFeature time=sol.feature(t.time);Map<String,Object> settings=new LinkedHashMap<>();
    for(String k:new String[]{"tlist","rtol","maxstepconstraintbdf","maxstepbdf","initialstepbdfactive","initialstepbdf","consistent","probefreq","probesel","tstepsbdf"})settings.put(k,prop(time,k));
    try{settings.put("initialstepbdfactive",time.getBoolean("initialstepbdfactive"));}catch(Exception ignored){}
    try{settings.put("initialstepbdf",time.getDouble("initialstepbdf"));}catch(Exception ignored){}
    try{settings.put("maxstepbdf",time.getDouble("maxstepbdf"));}catch(Exception ignored){}
    Map<String,Object> rows=new LinkedHashMap<>();for(String[] pair:TABLES){if(Arrays.asList(m.result().table().tags()).contains(pair[0]))rows.put(pair[0],m.result().table(pair[0]).getNRows());else rows.put(pair[0],-1);}
    return map("status","SUCCESS","operation","native_saved_transient_inspect","solver",t.sol,"compile",t.compile,"variables",t.vars,"time_feature",t.time,"study",t.study,"study_step",t.step,"features",tree,"pvals_count",p.length,"t_min",p[0],"t_max",p[p.length-1],"last_solnum",p.length,"u_count",u.length,"u_sha256",uhash,"u_finite",true,"udot",derivative,"dof_mapping_sha256",mappingHash(sol),"solver_readback",settings,"nonlinear_readback",nonlinear(time,t.sol+"/"+t.time,null),"table_rows",rows);
  }
  static void table(Model m,String tag,String filename) {
    if(!Arrays.asList(m.result().table().tags()).contains(tag))return;
    TableFeature f=m.result().table(tag);System.out.println("<<<PROBE_TABLE_START:"+filename+">>>");System.out.println("% Table: "+tag);
    String[] headers=f.getColumnHeaders();if(headers!=null)System.out.println("% "+String.join(" | ",headers));
    for(double[] row:f.getReal()){StringJoiner j=new StringJoiner(" ");for(double d:row)j.add(String.format(Locale.ROOT,"%.17g",d));System.out.println(j);}
    System.out.println("<<<PROBE_TABLE_END:"+filename+">>>");
  }
  public static void main(String[] a)throws Exception {
    if(a.length<2)throw new IllegalArgumentException("inspect source | extend source output expectedStart end dt rtol maxstep ntolfact");
    String mode=a[0];if(!mode.equals("inspect") && !mode.equals("extend"))throw new IllegalArgumentException("Unknown mode: "+mode);
    Model m=ModelUtil.loadCopy("ContinuationCopy",a[1]);Tags t=discover(m);Map<String,Object> before=snapshot(m,t);
    if(mode.equals("inspect")){emit(before);return;}
    if(a.length!=9)throw new IllegalArgumentException("extend requires source,output,expectedStart,end,dt,rtol,maxstep,ntolfact");
    String output=a[2];double expected=Double.parseDouble(a[3]),end=Double.parseDouble(a[4]),dt=Double.parseDouble(a[5]);
    if(a[1].equalsIgnoreCase(output))throw new IllegalArgumentException("Output must differ from immutable source");
    SolverSequence sol=m.sol(t.sol);double[] oldTimes=sol.getPVals();double start=oldTimes[oldTimes.length-1];
    if(Math.abs(start-expected)>1e-4 || !Double.isFinite(end) || end<=start || dt<=0 || !Double.isFinite(dt))throw new IllegalStateException("Invalid native start/end/dt: start="+start+", expected="+expected);

    // Compute continuation tlist: if start is off the dt grid, add a micro-step to land on the grid
    double rem = start / dt - Math.floor(start / dt);
    String tlist;
    double gridRef;
    if (rem > 1e-6 && rem < 1.0 - 1e-6) {
        gridRef = Math.ceil(start / dt) * dt;
        tlist = String.format(Locale.US, "%.17g, range(%.17g,%.17g,%.17g)", start, gridRef, dt, end);
    } else {
        gridRef = start;
        tlist = String.format(Locale.US, "range(%.17g,%.17g,%.17g)", start, dt, end);
    }
    if(Math.abs((end-gridRef)/dt-Math.rint((end-gridRef)/dt))>1e-6)throw new IllegalStateException("End must lie on output grid");

    double[] nativeU=sol.getU(oldTimes.length);String nativeMap=mappingHash(sol);String nativeHash=vectorHash(nativeU,true);
    if(Arrays.asList(m.sol().tags()).contains(SEED)){if(!m.sol(SEED).isEmpty())throw new IllegalStateException("Nonempty seed tag collision");m.sol().remove(SEED);}
    sol.copySolution(SEED);SolverSequence seed=m.sol(SEED);
    if(!Arrays.equals(seed.getPVals(),oldTimes) || !nativeHash.equals(vectorHash(seed.getU(oldTimes.length),true)))throw new IllegalStateException("Native seed copy mismatch");
    if(Boolean.TRUE.equals(((Map<?,?>)before.get("udot")).get("available")) && !((Map<?,?>)before.get("udot")).get("sha256").equals(vectorHash(seed.getUDot(oldTimes.length),false)))throw new IllegalStateException("Native seed derivative mismatch");

    System.out.println("Configuring continuation tlist: " + tlist);
    m.study(t.study).feature(t.step).set("tlist",tlist);
    m.study(t.study).feature(t.step).set("usertol","on");m.study(t.study).feature(t.step).set("rtol",a[6]);
    SolverFeature time=sol.feature(t.time);time.set("tlist",tlist);time.set("probesel","all");time.set("probefreq","tsteps");time.set("rtol",a[6]);time.set("maxstepconstraintbdf","const");time.set("maxstepbdf",a[7]);
    if(nonlinear(time,t.sol+"/"+t.time,a[8]).isEmpty())throw new IllegalStateException("Cannot verify native nonlinear tolerance factor");
    SolverFeature vars=sol.feature(t.vars);vars.set("control","user");vars.set("initmethod","sol");vars.set("initsol",SEED);vars.set("initsoluse","current");vars.set("solnum","manual");vars.set("manualsolnum",oldTimes.length);vars.set("notsolmethod","sol");vars.set("notsol",SEED);vars.set("notsoluse","current");vars.set("notmanualsolnum",oldTimes.length);vars.set("cname",new String[]{"t","timestep"});vars.set("clist",new String[]{Double.toString(start),Double.toString(dt)});
    if(!"user".equals(vars.getString("control")) || !SEED.equals(vars.getString("initsol")) || vars.getDoubleArray("manualsolnum")[0]!=oldTimes.length)throw new IllegalStateException("Initial state settings failed readback");
    sol.clearSolutionData();
    // Compile only the transient equations and initialize its Variables; skip Stationary.
    sol.runFromTo(t.compile,t.vars,false);
    double[] initialized=sol.getU(1);double[] initTime=sol.getPVals();
    if(initTime.length!=1 || Math.abs(initTime[0]-start)>1e-4 || initialized.length!=nativeU.length || !nativeMap.equals(mappingHash(sol)))throw new IllegalStateException("Initialized time/DOF mapping differs from native source");
    double maxDifference=0;for(int i=0;i<nativeU.length;i++){if(!Double.isFinite(initialized[i]))throw new IllegalStateException("Nonfinite initialized U");maxDifference=Math.max(maxDifference,Math.abs(initialized[i]-nativeU[i]));if(Math.abs(initialized[i]-nativeU[i])>1e-11*Math.max(1,Math.abs(nativeU[i])))throw new IllegalStateException("Initial U differs from source at DOF "+i);}
    Map<String,Object> initializedDerivative;
    try{double[] du=sol.getUDot(1),nativeDu=seed.getUDot(oldTimes.length);int nonfinite=0;double diff=0;for(int i=0;i<du.length;i++){if(!Double.isFinite(du[i]))nonfinite++;else if(i<nativeDu.length && Double.isFinite(nativeDu[i]))diff=Math.max(diff,Math.abs(du[i]-nativeDu[i]));}initializedDerivative=map("available",true,"count",du.length,"nonfinite",nonfinite,"sha256",vectorHash(du,false),"max_abs_difference_from_native",diff,"same_count",du.length==nativeDu.length);}
    catch(Exception e){initializedDerivative=map("available",false,"reason",e.toString());}
    System.out.println("<<<CONTINUATION_INITIALIZED>>>");System.out.println(json(map("source_t_max",start,"source_u_sha256",nativeHash,"initialized_u_sha256",vectorHash(initialized,true),"initial_max_abs_difference",maxDifference,"native_seed_derivative",before.get("udot"),"initialized_derivative",initializedDerivative,"derivative_policy","Full native seed preserved; Variables selects saved transient state; original bweuler consistent initialization retained and may recompute initial derivative", "run_from",t.compile,"run_to",t.time,"stationary_excluded",true,"consistent",prop(time,"consistent"))));
    for(String[] pair:TABLES){if(Arrays.asList(m.result().table().tags()).contains(pair[0]))m.result().table(pair[0]).clearTableData();}
    long begin=System.nanoTime();
    System.out.println("Starting transient solve from " + t.compile + " to " + t.time + " (" + start + "s -> " + end + "s)...");
    sol.runFromTo(t.compile,t.time,false);
    double solveSeconds=(System.nanoTime()-begin)/1e9;
    double[] times=sol.getPVals();if(times.length<2 || Math.abs(times[0]-start)>1e-4 || Math.abs(times[times.length-1]-end)>1e-4 || times[times.length-1]<=start)throw new IllegalStateException("New solution does not span requested continuation interval");
    for(int i=0;i<times.length;i++)if(times[i]<start-1e-8 || !Double.isFinite(times[i]) || (i>0 && times[i]<=times[i-1]))throw new IllegalStateException("Invalid new solution times");
    for(String[] pair:TABLES)table(m,pair[0],pair[1]);
    String message=time.getString("message");System.out.println("<<<T1_MSG_START>>>");System.out.println(message);System.out.println("<<<T1_MSG_END>>>");
    seed.clearSolutionData();if(!seed.isEmpty())throw new IllegalStateException("Seed history was not cleared");
    Map<String,Object> result=snapshot(m,t);result.put("operation","continue_re2m_native_last_state");result.put("std1_solve_s",0.0);result.put("std2_solve_s",solveSeconds);result.put("saved_mph",output);result.put("saved_solution_t_min",times[0]);result.put("source_t_max",start);result.put("initial_max_abs_difference",maxDifference);result.put("initialized_derivative",initializedDerivative);result.put("seed_history_cleared_before_save",true);
    Map<String,Object> params=new LinkedHashMap<>();
    for(String k:new String[]{"D","U0","rho0","L_span","ReD"}){try{params.put(k,m.param().evaluate(k));}catch(Exception ignored){}}
    try{params.put("alpha_rad",m.param().evaluate("alpha"));}catch(Exception ignored){}
    result.put("parameters",params);
    m.save(output);emit(result);
  }
}
