/*
 * The conversion steps are those of Dex2jar in dex2jar 2.4.28 (https://github.com/ThexXTURBOXx/dex2jar),
 * Copyright (c) the dex2jar authors, Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0).
 */
package popcornbox.dex;

import com.googlecode.d2j.converter.IR2JConverter;
import com.googlecode.d2j.dex.ClassVisitorFactory;
import com.googlecode.d2j.dex.Dex2Asm;
import com.googlecode.d2j.dex.LambadaNameSafeClassAdapter;
import com.googlecode.d2j.node.DexClassNode;
import com.googlecode.d2j.node.DexFileNode;
import com.googlecode.d2j.node.DexMethodNode;
import com.googlecode.d2j.reader.BaseDexFileReader;
import com.googlecode.d2j.reader.DexFileReader;
import com.googlecode.d2j.reader.MultiDexFileReader;
import com.googlecode.dex2jar.ir.IrMethod;
import java.io.IOException;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.function.BiConsumer;
import org.objectweb.asm.AsmBridge;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;
import org.objectweb.asm.tree.AbstractInsnNode;
import org.objectweb.asm.tree.JumpInsnNode;
import org.objectweb.asm.tree.LabelNode;
import org.objectweb.asm.tree.MethodNode;

/**
 * Turns Android bytecode into JVM classes like dex2jar's Dex2jar, in much less memory: a class is read with its code
 * only when it is its turn, and {@link SparseUnSSATransformer} and {@link SparseRegAssignTransformer} replace the two steps that large methods blow up.
 */
public final class DexConverter {

    private static final int CONFIG = DexFileReader.DONT_SANITIZE_NAMES | DexFileReader.COMPUTE_FRAMES
            | DexFileReader.IGNORE_READ_EXCEPTION;

    /** The JVM does not load a class with a longer method. */
    private static final int MAX_CODE = 65535;

    /** A jump further than this may become a longer instruction when the class is written. */
    private static final int NEAR = 32000;

    private static final SparseUnSSATransformer UNSSA = new SparseUnSSATransformer();

    private static final SparseRegAssignTransformer REG_ASSIGN = new SparseRegAssignTransformer();

    private DexConverter() {
    }

    /** @param out gets each class: its internal name (a/b/C) and its bytes. */
    public static void convert(byte[] dex, BiConsumer<String, byte[]> out) throws IOException {
        BaseDexFileReader reader = MultiDexFileReader.open(dex);
        // Names, parents and inner classes of all: what the conversion of one class asks about the others.
        DexFileNode outline = new DexFileNode();
        reader.accept(outline, CONFIG | DexFileReader.SKIP_CODE);
        Map<String, String> parents = new HashMap<>();
        for (DexClassNode node : outline.clzs) {
            if (node.superClass != null) {
                parents.put(internalName(node.className), internalName(node.superClass));
            }
        }
        new Converter().convertAll(reader, outline, name -> writer(parents, out));
    }

    private static String internalName(String type) {
        return type.endsWith(";") ? type.substring(1, type.length() - 1) : type;
    }

    private static ClassVisitor writer(Map<String, String> parents, BiConsumer<String, byte[]> out) {
        ClassWriter writer = new FrameWriter(parents);
        LambadaNameSafeClassAdapter names = new LambadaNameSafeClassAdapter(writer, true);
        return new ClassVisitor(Opcodes.ASM9, names) {
            @Override
            public void visitEnd() {
                super.visitEnd();
                byte[] data;
                try {
                    data = writer.toByteArray();
                } catch (RuntimeException ex) { // the others may do without this class
                    System.err.println("DexConverter: no class " + names.getClassName() + ": " + ex);
                    return;
                }
                out.accept(names.getClassName(), data);
            }
        };
    }

    private static final class Converter extends Dex2Asm {

        void convertAll(BaseDexFileReader reader, DexFileNode outline, ClassVisitorFactory factory) {
            Map<String, Clz> classes = collectClzInfo(outline);
            int count = reader.getClassNames().size();
            for (int i = 0; i < count; i++) {
                DexFileNode one = new DexFileNode();
                reader.accept(one, i, CONFIG);
                for (DexClassNode node : one.clzs) {
                    convertClass(outline, node, factory, classes);
                }
            }
        }

        /** A method that cannot be converted, or is too long for the JVM, throws when called; the rest works. */
        @Override
        public void convertCode(DexMethodNode method, MethodVisitor visitor, ClzCtx context) {
            MethodNode code = new MethodNode(Opcodes.ASM9, method.access, method.method.getName(),
                    method.method.getDesc(), null, null);
            try {
                super.convertCode(method, code, context);
            } catch (RuntimeException ex) {
                replaceCode(code, method, ex.toString());
            }
            code.instructions.add(new LabelNode());
            code.accept(visitor);
            if (size(code) > MAX_CODE) {
                replaceCode(code, method, "longer than the JVM allows");
                AsmBridge.replaceMethodWriter(AsmBridge.searchMethodWriter(visitor), code);
            }
        }

        private static void replaceCode(MethodNode code, DexMethodNode method, String why) {
            String message = "Not converted: " + method.method.getOwner() + method.method.getName() + ": " + why;
            System.err.println("DexConverter: " + message);
            code.instructions.clear();
            code.tryCatchBlocks.clear();
            if (code.localVariables != null) {
                code.localVariables.clear();
            }
            code.visitTypeInsn(Opcodes.NEW, "java/lang/UnsupportedOperationException");
            code.visitInsn(Opcodes.DUP);
            code.visitLdcInsn(message);
            code.visitMethodInsn(Opcodes.INVOKESPECIAL, "java/lang/UnsupportedOperationException", "<init>",
                    "(Ljava/lang/String;)V", false);
            code.visitInsn(Opcodes.ATHROW);
            code.visitMaxs(3, 0);
        }

        /**
         * The length of code that was just written, from where its labels (one is at the end) are. ASM's own check is no help: dex2jar
         * comes with a copy of ASM without it, and either may be first on the class path.
         */
        private static int size(MethodNode code) {
            int at = 0;
            int longer = 0;
            for (AbstractInsnNode insn : code.instructions) {
                if (insn instanceof LabelNode) {
                    at = ((LabelNode) insn).getLabel().getOffset();
                } else if (insn instanceof JumpInsnNode
                        && Math.abs(((JumpInsnNode) insn).label.getLabel().getOffset() - at) > NEAR) {
                    longer += 5;
                }
            }
            return at + longer;
        }

        @Override
        public void optimize(IrMethod method) {
            T_CLEAN_LABEL.transform(method);
            T_DEAD_CODE.transform(method);
            T_REMOVE_LOCAL.transform(method);
            T_REMOVE_CONST.transform(method);
            T_ZERO.transform(method);
            if (T_NPE.transformReportChanged(method)) {
                T_DEAD_CODE.transform(method);
                T_REMOVE_LOCAL.transform(method);
                T_REMOVE_CONST.transform(method);
            }
            T_NEW.transform(method);
            T_FILL_ARRAY.transform(method);
            T_AGG.transform(method);
            T_MULTI_ARRAY.transform(method);
            T_VOID_INVOKE.transform(method);
            T_DEAD_CODE.transform(method);
            T_REMOVE_LOCAL.transform(method);
            T_REMOVE_CONST.transform(method);
            T_TYPE.transform(method);
            UNSSA.transform(method);
            REG_ASSIGN.transform(method);
            T_TRIM_EX.transform(method);
        }

        @Override
        public void ir2j(IrMethod method, MethodVisitor visitor, ClzCtx context) {
            new IR2JConverter().optimizeSynchronized(false).clzCtx(context).ir(method).asm(visitor).convert();
        }

    }

    /** Works out stack frames; the plugin's own classes cannot be loaded for that, their parents are in the map. */
    private static final class FrameWriter extends ClassWriter {

        private final Map<String, String> parents;

        FrameWriter(Map<String, String> parents) {
            super(ClassWriter.COMPUTE_FRAMES);
            this.parents = parents;
        }

        @Override
        protected String getCommonSuperClass(String first, String second) {
            if (first.equals(second)) {
                return first;
            }
            Set<String> above = new HashSet<>();
            above.add(first);
            while (parents.containsKey(first)) {
                first = parents.get(first);
                above.add(first);
            }
            while (parents.containsKey(second)) {
                second = parents.get(second);
                if (above.contains(second)) {
                    return second;
                }
            }
            try {
                return super.getCommonSuperClass(first, second);
            } catch (Throwable t) {
                return "java/lang/Object";
            }
        }

    }

}
