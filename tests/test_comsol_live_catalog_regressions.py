"""Real COMSOL 6.4 regression cases from the 671-entry runtime audit."""

import sys

import pytest

from hydro_disturb_bench.comsol_java import bridge
from hydro_disturb_bench.mcp.tools_workflow import execute_java

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def installed():
    try:
        bridge.find_comsol_root()
    except bridge.ComsolConnectionError:
        pytest.skip("Live COMSOL installation required")


def check(code, **kwargs):
    response = execute_java(code, timeout_sec=300, **kwargs)
    assert response["status"] == "SUCCESS", response
    assert "RUNTIME_CHECK_OK" in response["log"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL search path")
def test_standalone_cad():
    check(
        """
        ModelNode c = model.component().create("comp1",true);
        GeomSequence g = c.geom().create("geom1",3);
        g.create("blk1","Block");
        g.run();
        if (g.getNDomains()!=1) throw new IllegalStateException("missing domain");
        System.out.println("RUNTIME_CHECK_OK");
    """,
        standalone=True,
    )


def test_legacy_plasma_dimensions():
    check("""
        ModelNode c = model.component().create("comp1",true);
        GeomSequence g = c.geom().create("geom1",1);
        g.create("i1","Interval");
        g.run();
        c.physics().create("be1","Boltzmann","geom1");
        ModelNode z = model.component().create("comp0",true);
        z.physics().create("be2","TwoTermBoltzmann");
        if (!c.physics("be1").tag().equals("be1") || !z.physics("be2").tag().equals("be2"))
            throw new IllegalStateException("missing plasma interface");
        System.out.println("RUNTIME_CHECK_OK");
    """)


def test_nested_couplings():
    check("""
        String[][] cases = {
            {"AcousticStructureBoundary","CouplingThermoviscousBoundaryLayerImpedance",
             "PressureAcoustics","SolidMechanics"},
            {"AcousticAcousticBoundary","CouplingImpedance","PressureAcoustics","PressureAcoustics"},
            {"PhaseTransformationStrain","Annealing","HeatTransfer","SolidMechanics",
             "AusteniteDecomposition"}
        };
        int index=0;
        for (String[] row:cases) {
            Model m = ModelUtil.create("Probe"+(++index));
            try {
                ModelNode c=m.component().create("comp1",true);
                GeomSequence g=c.geom().create("geom1",3);
                g.create("blk1","Block");
                g.run();
                for(int i=2;i<row.length;i++) c.physics().create("host"+i,row[i],"geom1");
                c.multiphysics().create("mpmain",row[0],"geom1");
                c.multiphysics("mpmain").create("child1",row[1],row[1].equals("Annealing")?3:2);
                if (!c.multiphysics("mpmain").feature("child1").tag().equals("child1"))
                    throw new IllegalStateException(row[1]);
            } finally {ModelUtil.remove(m.tag());}
        }
        System.out.println("RUNTIME_CHECK_OK");
    """)


def test_hidden_vm_formulation():
    # Keep this failure visible. Do not count a catalog match as a working interface.
    check("""
        ModelNode c = model.component().create("comp1",true);
        GeomSequence g=c.geom().create("geom1",3);
        g.create("blk1","Block");
        g.run();
        c.physics().create("vmft","VmFormulationTest","geom1");
        if (!c.physics("vmft").tag().equals("vmft")) throw new IllegalStateException("missing vmft");
        System.out.println("RUNTIME_CHECK_OK");
    """)
