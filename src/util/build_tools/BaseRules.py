# Copyright (C) 2009 Jon Howell (jonh@jonh.net) and Jeremy Elson
# (jelson@gmail.com).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import os

from .util import *
from . import SpecialRules
from SCons.Script import *


class Platform:
    def __init__(self, extra_peripherals, extra_cflags):
        self.extra_peripherals = parse_peripherals(extra_peripherals)
        self.extra_cflags = extra_cflags
        self.env_to_ifdefs = []
        self.use_cpp = False
        self.use_lto = True

    def configure_compiler(self, env, compiler_prefix):
        ccache = which("ccache")
        if ccache:
            compiler_prefix = f"{ccache} {compiler_prefix}"

        compiler = "g++" if self.use_cpp else "gcc"
        env.Replace(CC=compiler_prefix + compiler)
        env.Replace(CXX=compiler_prefix + compiler)
        env.Replace(AS=compiler_prefix + "as")
        env.Replace(AR=compiler_prefix + "gcc-ar")
        env.Replace(RANLIB=compiler_prefix + "gcc-ranlib")

        env.Append(
            BUILDERS={
                "MakeLSS": Builder(
                    src_suffix=".elf",
                    suffix=".lss",
                    action=env.SpinnerAction(
                        f"{compiler_prefix}objdump -h -S --syms $SOURCE > $TARGET", "Disassembling"
                    ),
                ),
                "ShowSizes": Builder(
                    src_suffix=".elf",
                    suffix="show_sizes",
                    action=Action(f"{compiler_prefix}size $SOURCE", ""),
                ),
                "HexFile": Builder(
                    src_suffix=".elf",
                    suffix=".hex",
                    action=env.SpinnerAction(
                        f"{compiler_prefix}objcopy $SOURCE -O ihex $TARGET",
                        "Creating hex",
                        use_source=False,
                    ),
                ),
                "BinFile": Builder(
                    src_suffix=".elf",
                    suffix=".bin",
                    action=env.SpinnerAction(
                        f"{compiler_prefix}objcopy $SOURCE -O binary $TARGET",
                        "Creating bin",
                        use_source=False,
                    ),
                ),
            }
        )

    def common_libs(self, target):
        src_files = []

        # add all hardware-agnostic core source files
        src_files.extend(cglob(os.path.join(SRC_ROOT, "lib", "core")))

        # add core source files for this hardware platform
        src_files.extend(self.platform_lib_source_files())

        # add source files for all peripherals requested by this app
        for periph_name in target.peripherals + self.extra_peripherals:
            # First check if the peripheral has special build rules
            if periph_name in SpecialRules.PERIPHERALS:
                src_files.extend(SpecialRules.PERIPHERALS[periph_name]["src"])
            else:
                # check the hardware-agnostic, hardware-specific, and
                # third-party peripheral directories for a subdirectory
                # matching the peripheral name
                periph_dirs = [
                    os.path.join(SRC_ROOT, "lib", "periph", periph_name),
                    os.path.join(SRC_ROOT, "lib", "chip", self.periph_dir(), periph_name),
                    os.path.join(PROJECT_ROOT, "ext", "periph", periph_name),
                ]
                dir_found = False
                for periph_dir in periph_dirs:
                    if os.path.exists(periph_dir):
                        dir_found = True
                        src_files.extend(cglob(periph_dir))
                if not dir_found:
                    die(f"Periph {periph_name} has no source paths (looked in {periph_dirs})")

        return src_files

    def common_cflags(self):
        retval = self.extra_cflags + [
            "-Wall",
            "-Werror",
            "-g",
            f"-DGIT_COMMIT={commit_hash()}",
        ]
        if self.use_lto:
            retval.append("-flto=auto")
        retval.append("-std=gnu++11" if self.use_cpp else "-std=gnu99")
        for e in self.env_to_ifdefs:
            if e in os.environ:
                retval.append(f'-D{e}=\\"{os.environ[e]}\\"')
        return retval

    def common_include_dirs(self, target):
        inc_dirs = [
            os.path.join(SRC_ROOT, "lib"),
            # third-party libraries live under ext/; rooting here lets them
            # be included the same way as src/lib (e.g. "periph/fatfs/ff.h")
            os.path.join(PROJECT_ROOT, "ext"),
            ".",  # app source code directory
        ]

        # Check if any peripherals specify a special include directory
        for periph_name in target.peripherals + self.extra_peripherals:
            if periph_name in SpecialRules.PERIPHERALS:
                periph = SpecialRules.PERIPHERALS[periph_name]
                for incdir in periph.get("incdir", []):
                    inc_dirs.append(os.path.join(PROJECT_ROOT, incdir))

        return inc_dirs

    def common_ld_flags(self, target):
        return [
            "-Wl,--fatal-warnings",  # linker should fail on warning
            "-Wl,--gc-sections",  # garbage-collect unused functions
        ]

    # Where a target's build products for this platform go, e.g.
    # build/datalogger/stm32
    def build_obj_dir(self, target):
        return os.path.join(BUILD_ROOT, target.name, self.name())

    # The binary's base name: the target name, tagged with the git commit
    # hash when TAG_BUILD is set in the environment.
    def program_name(self, target):
        if "TAG_BUILD" not in os.environ:
            return target.name
        if repo_is_dirty():
            raise Exception("Can't tag builds from dirty repos. Clean up!")
        return f"{target.name}-{commit_hash()}"

    # Every compiler flag for a target on this platform: the platform's,
    # then the app's, then command-line --define KEY=VAL (repeatable) as
    # -DKEY=VAL. The command line comes last and replaces any earlier
    # definition of the same macro, whether an SConstruct/extra_cflags
    # default or the automatic GIT_COMMIT stamp: the macro is undefined
    # first, because the compiler rejects a second -D of a defined one.
    # Same quoting rules as an extra_cflags entry, e.g.
    #   scons --define 'FOO=\"bar\"'
    def all_cflags(self, target):
        cli_defines = []
        for define in GetOption("rulos_defines") or []:
            cli_defines += ["-U" + define.split("=", 1)[0], "-D" + define]
        return self.cflags() + target.cflags() + cli_defines

    def make_env(self):
        scons_tools = os.path.join(os.path.dirname(__file__), "scons_tools")
        env = Environment(
            ENV={"PATH": os.environ["PATH"]},
            tools=["default", "spinner"],
            toolpath=[scons_tools],
            SPINNER_DISABLE=GetOption("verbose"),
        )
        env["SPINNER_PREFIX"] = self.name()
        return env

    def build(self, target):
        env = self.make_env()
        env.Decider("MD5-timestamp")

        # We're pretending the sources appear in build_obj_dir, so they look
        # adjacent to the build output.
        build_obj_dir = self.build_obj_dir(target)
        env.VariantDir(build_obj_dir, PROJECT_ROOT, duplicate=0)

        # e.g., /build/datalogger/stm32/datalogger
        program_path_stem = os.path.join(build_obj_dir, self.program_name(target))

        # e.g., /build/datalogger/stm32/datalogger.elf
        program_path = program_path_stem + self.target_suffix()

        # Export names & paths to subclasses and converter actions
        env.Replace(RulosBuildObjDir=build_obj_dir)
        env.Replace(RulosTargetName=target.name)
        env.Replace(RulosProgramPathStem=program_path_stem)
        env.Replace(RulosProgramPath=program_path)
        env.Replace(RulosProjectRoot=PROJECT_ROOT)

        self.configure_env(env)

        platform_lib_srcs = [os.path.join(build_obj_dir, s) for s in self.common_libs(target)]
        # The compiler flags go on LINKFLAGS too (LTO needs matching
        # compile/link flags).
        env.Append(CCFLAGS=self.all_cflags(target))
        env.Append(LINKFLAGS=self.all_cflags(target))
        env.Append(LINKFLAGS=self.ld_flags(target))
        env.Append(CPPPATH=self.include_dirs(target))
        env.Append(CPPPATH=os.path.join(build_obj_dir, "src"))

        # Add a linker flag so gcc generates a map, and modify the standard
        # Program builder to know that map generation is a side-effect of
        # compilation
        map_filename = f"{program_path_stem}.map"
        env.Append(LINKFLAGS=f"-Wl,-Map={map_filename},--cref")

        def map_emitter(scons_target, source, env):
            assert len(scons_target) == 1
            assert str(scons_target[0]) == os.path.abspath(env["RulosProgramPath"])
            scons_target.append(map_filename)
            return scons_target, source

        env.Append(PROGEMITTER=[map_emitter])

        # Build the lib
        rocket_lib = env.StaticLibrary(
            os.path.join(build_obj_dir, "src", "lib", "rocket"), source=platform_lib_srcs
        )
        for converter in SpecialRules.CONVERTERS + target.extra_converters:
            converter_output = env.Command(
                source=[os.path.join(build_obj_dir, p) for p in converter.script_input],
                target=os.path.join(build_obj_dir, converter.intermediate_file),
                action=env.SpinnerAction(converter.action, "Generating", use_source=False),
            )
            env.Depends(
                os.path.join(build_obj_dir, converter.dependent_source),
                os.path.join(build_obj_dir, converter.intermediate_file),
            )

        # Build the app
        target_sources = [
            os.path.join(build_obj_dir, s)
            for s in target.sources + self.platform_specific_app_sources()
        ]

        app_binary = env.Program(program_path, source=target_sources + rocket_lib)
        lss = env.MakeLSS(app_binary)
        sizes = env.ShowSizes(app_binary)
        outputs = [app_binary, lss, sizes]
        self.post_configure(env, outputs)
        Default(outputs)
