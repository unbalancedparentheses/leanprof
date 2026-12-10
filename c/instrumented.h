/* Force-included by scripts/leanprof-cc in every C file it compiles: the
 * object then carries this text, which `leanprof doctor` looks for in each
 * package's .lake/build to find instrumented objects that no run set aside
 * (a build with LEAN_CC set to the wrapper by hand, a run of an older
 * leanprof, objects Lake took from its artifact cache). They would link
 * leanprof's runtime into a plain build, or fail to link without it. The
 * text must match `instrumentedMarker` in LeanprofCli.lean. */
__attribute__((used)) static const char leanprof_instrumented_object[] = "leanprof: instrumented object";
