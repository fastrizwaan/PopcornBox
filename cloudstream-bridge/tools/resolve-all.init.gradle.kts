// Used by update-maven-sources.sh: resolves each project's compile and runtime
// class paths (tests included), on top of what the build tasks resolve.
allprojects {
    tasks.register("resolveAll") {
        notCompatibleWithConfigurationCache("resolves configurations")
        doLast {
            project.configurations
                .filter { it.isCanBeResolved && (it.name.endsWith("CompileClasspath") || it.name.endsWith("RuntimeClasspath")) }
                .forEach { it.resolve() }
        }
    }
}
