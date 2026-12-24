package popcornbox.dex;

import com.googlecode.dex2jar.ir.ET;
import com.googlecode.dex2jar.ir.IrMethod;
import com.googlecode.dex2jar.ir.expr.Local;
import com.googlecode.dex2jar.ir.expr.Value;
import com.googlecode.dex2jar.ir.expr.Value.VT;
import com.googlecode.dex2jar.ir.stmt.AssignStmt;
import com.googlecode.dex2jar.ir.stmt.BaseSwitchStmt;
import com.googlecode.dex2jar.ir.stmt.JumpStmt;
import com.googlecode.dex2jar.ir.stmt.LabelStmt;
import com.googlecode.dex2jar.ir.stmt.Stmt;
import com.googlecode.dex2jar.ir.stmt.Stmt.ST;
import com.googlecode.dex2jar.ir.ts.Cfg;
import java.util.BitSet;
import java.util.HashMap;
import java.util.Map;

/**
 * Which locals of a method can still be read at a statement, as bits by {@link Local#lsIndex}.
 * <p>
 * Kept for labels only; the statements between them follow in {@link #visit}. Needs {@link Cfg#createCFG} first.
 */
final class LiveLocals {

    /** What the phis of a label read when it is reached from a statement. */
    interface PhiReads {

        /** @param throwing whether it is reached by an exception, so before the statement has assigned anything */
        void add(LabelStmt label, Stmt from, boolean throwing, BitSet live);

    }

    interface Visitor {

        /**
         * @param live     at the statement
         * @param liveNext at the statement after it, or null when that is not where it goes on
         */
        void visit(Stmt stmt, BitSet live, BitSet liveNext);

    }

    private static final BitSet NONE = new BitSet();

    private final IrMethod method;

    private final PhiReads phiReads;

    private final Map<LabelStmt, BitSet> atLabel = new HashMap<>();

    LiveLocals(IrMethod method, PhiReads phiReads) {
        this.method = method;
        this.phiReads = phiReads;
        while (sweep(null)) {
            // loops: until nothing is added any more
        }
    }

    /** At a label, the locals its phis assign included if they are read later. */
    BitSet at(LabelStmt label) {
        return atLabel.getOrDefault(label, NONE);
    }

    /** From the last statement to the first. The sets are only valid during the call. */
    void visit(Visitor visitor) {
        sweep(visitor);
    }

    private boolean sweep(Visitor visitor) {
        boolean changed = false;
        BitSet live = new BitSet();
        BitSet next = new BitSet();
        for (Stmt p = method.stmts.getLast(); p != null; p = p.getPre()) {
            boolean goesOn = p.st.canContinue() && p.getNext() != null;
            if (visitor != null) {
                next.clear();
                next.or(live);
            }
            if (!goesOn) {
                live.clear();
            } else if (p.getNext().st == ST.LABEL) {
                live.clear();
                enter((LabelStmt) p.getNext(), p, false, live);
            }
            if (p.st.canBranch()) {
                enter(((JumpStmt) p).getTarget(), p, false, live);
            }
            if (p.st.canSwitch()) {
                BaseSwitchStmt bs = (BaseSwitchStmt) p;
                for (LabelStmt target : bs.targets) {
                    enter(target, p, false, live);
                }
                enter(bs.defaultTarget, p, false, live);
            }
            if ((p.st == ST.ASSIGN || p.st == ST.IDENTITY) && p.getOp1().vt == VT.LOCAL) {
                live.clear(((Local) p.getOp1()).lsIndex);
                read(p.getOp2(), live);
            } else if (p.et == ET.E1) {
                read(p.getOp(), live);
            } else if (p.et == ET.E2) {
                read(p.getOp1(), live);
                read(p.getOp2(), live);
            }
            if (p.exceptionHandlers != null) {
                for (LabelStmt handler : p.exceptionHandlers) {
                    enter(handler, p, true, live);
                }
            }
            if (visitor != null) {
                visitor.visit(p, live, goesOn ? next : null);
            } else if (p.st == ST.LABEL && !live.equals(at((LabelStmt) p))) {
                atLabel.put((LabelStmt) p, (BitSet) live.clone());
                changed = true;
            }
        }
        return changed;
    }

    private void enter(LabelStmt label, Stmt from, boolean throwing, BitSet live) {
        BitSet at = at(label);
        if (label.phis == null || label.phis.isEmpty()) {
            live.or(at);
            return;
        }
        BitSet passing = (BitSet) at.clone();
        for (AssignStmt phi : label.phis) {
            passing.clear(((Local) phi.getOp1()).lsIndex);
        }
        live.or(passing);
        phiReads.add(label, from, throwing, live);
    }

    private static void read(Value value, BitSet live) {
        Cfg.travel(value, local -> {
            live.set(local.lsIndex);
            return local;
        });
    }

}
