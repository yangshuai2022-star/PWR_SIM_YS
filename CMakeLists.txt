cmake_minimum_required(VERSION 3.18)
project(pwr_sim_ys_open_shell C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

set(CMAKE_SKIP_BUILD_RPATH FALSE)
set(CMAKE_BUILD_WITH_INSTALL_RPATH TRUE)
set(CMAKE_INSTALL_RPATH "${PROJECT_SOURCE_DIR}/lib;@loader_path/../lib")

set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
set(CMAKE_LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib")
foreach(cfg Release Debug RelWithDebInfo MinSizeRel)
    string(TOUPPER "${cfg}" cfg_uc)
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY_${cfg_uc} "${CMAKE_BINARY_DIR}/bin")
    set(CMAKE_LIBRARY_OUTPUT_DIRECTORY_${cfg_uc} "${CMAKE_BINARY_DIR}/lib")
endforeach()

add_library(sim_ys_core SHARED IMPORTED GLOBAL)
set_target_properties(sim_ys_core PROPERTIES
    INTERFACE_INCLUDE_DIRECTORIES "${PROJECT_SOURCE_DIR}/include"
)
if(WIN32)
    set_target_properties(sim_ys_core PROPERTIES
        IMPORTED_IMPLIB "${PROJECT_SOURCE_DIR}/lib/sim_ys_core.lib"
        IMPORTED_LOCATION "${PROJECT_SOURCE_DIR}/lib/sim_ys_core.dll"
    )
    # The public root and nested demos both put executables in the top-level build's bin directory.
    add_custom_target(sim_ys_core_runtime
        COMMAND ${CMAKE_COMMAND} -E make_directory "${CMAKE_BINARY_DIR}/bin"
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            "${PROJECT_SOURCE_DIR}/lib/sim_ys_core.dll"
            "${CMAKE_BINARY_DIR}/bin/sim_ys_core.dll"
        VERBATIM
    )
    add_dependencies(sim_ys_core sim_ys_core_runtime)
elseif(APPLE)
    set_target_properties(sim_ys_core PROPERTIES
        IMPORTED_LOCATION "${PROJECT_SOURCE_DIR}/lib/libsim_ys_core.dylib"
    )
else()
    set_target_properties(sim_ys_core PROPERTIES
        IMPORTED_LOCATION "${PROJECT_SOURCE_DIR}/lib/libsim_ys_core.so"
    )
endif()

set(SHELL_INCLUDES
    ${PROJECT_SOURCE_DIR}/include
    ${PROJECT_SOURCE_DIR}/core/config
    ${PROJECT_SOURCE_DIR}/devices/power
    ${PROJECT_SOURCE_DIR}/devices/analog
    ${PROJECT_SOURCE_DIR}/devices/logic
    ${PROJECT_SOURCE_DIR}/control/filters
    ${PROJECT_SOURCE_DIR}/control/compensators
    ${PROJECT_SOURCE_DIR}/control/threephase
    ${PROJECT_SOURCE_DIR}/peripherals
    ${PROJECT_SOURCE_DIR}/sil_abi
)

file(GLOB DEVICE_POWER_SRCS CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/devices/power/*.c")
file(GLOB DEVICE_ANALOG_SRCS CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/devices/analog/*.c")
file(GLOB DEVICE_LOGIC_SRCS CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/devices/logic/*.c")
file(GLOB CTRL_ALL_SRCS CONFIGURE_DEPENDS
    "${PROJECT_SOURCE_DIR}/control/filters/*.c"
    "${PROJECT_SOURCE_DIR}/control/compensators/*.c"
    "${PROJECT_SOURCE_DIR}/control/threephase/*.c"
)
file(GLOB PERIPH_ALL_SRCS CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/peripherals/*.c")

file(GLOB ABM_SRCS CONFIGURE_DEPENDS "${PROJECT_SOURCE_DIR}/devices/abm/*.c")
add_library(sim_ys_abm STATIC ${ABM_SRCS} ${DEVICE_ANALOG_SRCS} ${DEVICE_LOGIC_SRCS})
target_include_directories(sim_ys_abm PUBLIC ${PROJECT_SOURCE_DIR}/include
    ${PROJECT_SOURCE_DIR}/devices/analog ${PROJECT_SOURCE_DIR}/devices/logic)
target_link_libraries(sim_ys_abm PUBLIC sim_ys_core)
if(NOT WIN32)
    target_link_libraries(sim_ys_abm PUBLIC m)
endif()

function(add_shell_target tgt)
    add_executable(${tgt} ${ARGN})
    target_compile_definitions(${tgt} PRIVATE SIM_YS_SHARED=1)
    target_include_directories(${tgt} PRIVATE ${SHELL_INCLUDES})
    target_link_libraries(${tgt} PRIVATE sim_ys_core)
    if(MSVC)
        target_compile_options(${tgt} PRIVATE /O2 /W3 /utf-8)
    else()
        target_compile_options(${tgt} PRIVATE -O3 -Wall -Wextra -Werror)
        target_link_libraries(${tgt} PRIVATE m dl)
    endif()
endfunction()

add_shell_target(buck_vmc_sim
    topologies/buck_vmc/buck_vmc_sim.c
    core/config/sim_json.c
    devices/power/diode_pwl.c
    devices/power/mosfet_switch.c
    ${CTRL_ALL_SRCS}
    ${PERIPH_ALL_SRCS}
)
target_include_directories(buck_vmc_sim PRIVATE ${PROJECT_SOURCE_DIR}/topologies/buck_vmc)

add_shell_target(ti_buck_vmc_model
    user_config/projects/demo_buck_48v12v/03_user_plant.c
    core/config/sim_json.c
    devices/power/diode_pwl.c
    devices/power/mosfet_switch.c
    control/filters/iir_biquad.c
    control/compensators/discrete_tf.c
    ${PERIPH_ALL_SRCS}
)

add_shell_target(ti_dab_model
    demo/ti_digitalpower_sdk/tida_010054_dab/dab_runner.c
    core/config/sim_json.c
    ${PERIPH_ALL_SRCS}
)
add_shell_target(ti_psfb_model
    demo/ti_digitalpower_sdk/tidm_02000_psfb/psfb_runner.c
    core/config/sim_json.c
    ${PERIPH_ALL_SRCS}
)
add_shell_target(ti_srdab_model
    demo/ti_digitalpower_sdk/tida_010966_srdab/srdab_runner.c
    core/config/sim_json.c
    ${PERIPH_ALL_SRCS}
)
add_shell_target(ti_coupled_buck_model
    demo/ti_digitalpower_sdk/tidm_02022_multiphase_buck/model.c
    control/compensators/pi_pif_pid.c
    core/config/sim_json.c
    ${PERIPH_ALL_SRCS}
)
if(NOT MSVC)
    foreach(tgt ti_dab_model ti_psfb_model ti_srdab_model ti_coupled_buck_model)
        target_compile_options(${tgt} PRIVATE -Wvla)
    endforeach()
endif()

add_shell_target(buck_pcmc_demo
    topologies/buck_pcmc/buck_pcmc_demo.c
    core/config/sim_json.c
    devices/power/diode_pwl.c
    devices/power/mosfet_switch.c
    control/compensators/pi_pif_pid.c
    ${PERIPH_ALL_SRCS}
)

add_shell_target(buck_mna_demo
    examples/buck_mna_demo.c
    core/config/sim_json.c
    control/compensators/pi_pif_pid.c
    ${PERIPH_ALL_SRCS}
)

add_shell_target(mna_netlist_runner
    examples/mna_netlist_runner.c
    core/config/sim_json.c
    control/compensators/pi_pif_pid.c
    ${PERIPH_ALL_SRCS}
)

add_shell_target(ucc28180_pfc
    user_config/projects/ucc28180_082511/run.c
    devices/power/diode_pwl.c
)
target_include_directories(ucc28180_pfc PRIVATE ${PROJECT_SOURCE_DIR}/user_config/projects/ucc28180_082511)

add_shell_target(user_sim
    user_config/template_step_by_step/03_user_plant.c
    core/config/sim_json.c
    devices/power/diode_pwl.c
    devices/power/mosfet_switch.c
    control/filters/iir_biquad.c
    control/compensators/discrete_tf.c
    ${PERIPH_ALL_SRCS}
)
target_include_directories(user_sim PRIVATE ${PROJECT_SOURCE_DIR}/user_config/template_step_by_step)

# B2 Example Controller Plugin DLL / Dylib
add_library(sample_vmc_plugin SHARED examples/sil_plugin/sample_vmc_plugin.c)
target_include_directories(sample_vmc_plugin PRIVATE ${PROJECT_SOURCE_DIR}/include)
if(NOT MSVC)
    target_compile_options(sample_vmc_plugin PRIVATE -O3 -fvisibility=hidden -Wall -Wextra -Werror)
endif()

add_executable(abm_compensation examples/abm_compensation.c)
target_link_libraries(abm_compensation PRIVATE sim_ys_abm)
if(MSVC)
    target_compile_options(abm_compensation PRIVATE /O2 /W3)
else()
    target_compile_options(abm_compensation PRIVATE -O3 -Wall -Wextra -Werror)
endif()
if(UNIX AND NOT APPLE)
    set_target_properties(abm_compensation PROPERTIES INSTALL_RPATH "${PROJECT_SOURCE_DIR}/lib;$ORIGIN/../lib")
endif()

add_shell_target(current_mirror_ramp examples/current_mirror_ramp.c)
