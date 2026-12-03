cmake_minimum_required(VERSION 3.18)
project(pwr_sim_ys_open_shell C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

set(CMAKE_SKIP_BUILD_RPATH FALSE)
set(CMAKE_BUILD_WITH_INSTALL_RPATH TRUE)
set(CMAKE_INSTALL_RPATH "${CMAKE_SOURCE_DIR}/lib;@loader_path/../lib")

set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
set(CMAKE_LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib")
foreach(cfg Release Debug RelWithDebInfo MinSizeRel)
    string(TOUPPER "${cfg}" cfg_uc)
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY_${cfg_uc} "${CMAKE_BINARY_DIR}/bin")
    set(CMAKE_LIBRARY_OUTPUT_DIRECTORY_${cfg_uc} "${CMAKE_BINARY_DIR}/lib")
endforeach()

add_library(sim_ys_core SHARED IMPORTED GLOBAL)
set_target_properties(sim_ys_core PROPERTIES
    INTERFACE_INCLUDE_DIRECTORIES "${CMAKE_SOURCE_DIR}/include"
)
if(WIN32)
    set_target_properties(sim_ys_core PROPERTIES
        IMPORTED_IMPLIB "${CMAKE_SOURCE_DIR}/lib/sim_ys_core.lib"
        IMPORTED_LOCATION "${CMAKE_SOURCE_DIR}/lib/sim_ys_core.dll"
    )
elseif(APPLE)
    set_target_properties(sim_ys_core PROPERTIES
        IMPORTED_LOCATION "${CMAKE_SOURCE_DIR}/lib/libsim_ys_core.dylib"
    )
else()
    set_target_properties(sim_ys_core PROPERTIES
        IMPORTED_LOCATION "${CMAKE_SOURCE_DIR}/lib/libsim_ys_core.so"
    )
endif()

set(SHELL_INCLUDES
    ${CMAKE_SOURCE_DIR}/include
    ${CMAKE_SOURCE_DIR}/core/config
    ${CMAKE_SOURCE_DIR}/devices/power
    ${CMAKE_SOURCE_DIR}/devices/analog
    ${CMAKE_SOURCE_DIR}/devices/logic
    ${CMAKE_SOURCE_DIR}/control/filters
    ${CMAKE_SOURCE_DIR}/control/compensators
    ${CMAKE_SOURCE_DIR}/control/threephase
    ${CMAKE_SOURCE_DIR}/peripherals
    ${CMAKE_SOURCE_DIR}/sil_abi
)

file(GLOB DEVICE_POWER_SRCS CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/devices/power/*.c")
file(GLOB DEVICE_ANALOG_SRCS CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/devices/analog/*.c")
file(GLOB DEVICE_LOGIC_SRCS CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/devices/logic/*.c")
file(GLOB CTRL_ALL_SRCS CONFIGURE_DEPENDS
    "${CMAKE_SOURCE_DIR}/control/filters/*.c"
    "${CMAKE_SOURCE_DIR}/control/compensators/*.c"
    "${CMAKE_SOURCE_DIR}/control/threephase/*.c"
)
file(GLOB PERIPH_ALL_SRCS CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/peripherals/*.c")

function(add_shell_target tgt)
    add_executable(${tgt} ${ARGN})
    target_compile_definitions(${tgt} PRIVATE SIM_YS_SHARED=1)
    target_include_directories(${tgt} PRIVATE ${SHELL_INCLUDES})
    target_link_libraries(${tgt} PRIVATE sim_ys_core)
    if(MSVC)
        target_compile_options(${tgt} PRIVATE /O2 /W3)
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
target_include_directories(buck_vmc_sim PRIVATE ${CMAKE_SOURCE_DIR}/topologies/buck_vmc)

add_shell_target(buck_pcmc_demo
    topologies/buck_pcmc/buck_pcmc_demo.c
    devices/power/diode_pwl.c
    devices/power/mosfet_switch.c
    control/compensators/pi_pif_pid.c
    ${PERIPH_ALL_SRCS}
)

add_shell_target(run_plecs_model
    topologies/plecs_models/run_plecs_model.c
    topologies/boost_pfc_bridge/boost_pfc_model.c
    core/config/sim_json.c
    ${DEVICE_POWER_SRCS}
    ${DEVICE_ANALOG_SRCS}
    ${DEVICE_LOGIC_SRCS}
)
target_include_directories(run_plecs_model PRIVATE ${CMAKE_SOURCE_DIR}/topologies/boost_pfc_bridge)

add_shell_target(boost_trbdf2_replay
    topologies/boost_pfc_bridge/boost_trbdf2_replay.c
    topologies/boost_pfc_bridge/boost_pfc_model.c
    topologies/boost_pfc_bridge/boost_config.c
    core/config/sim_json.c
    ${DEVICE_POWER_SRCS}
)
target_include_directories(boost_trbdf2_replay PRIVATE ${CMAKE_SOURCE_DIR}/topologies/boost_pfc_bridge)

add_shell_target(user_sim
    user_config/template_step_by_step/03_user_plant.c
    core/config/sim_json.c
    devices/power/diode_pwl.c
    devices/power/mosfet_switch.c
    control/filters/iir_biquad.c
    control/compensators/discrete_tf.c
    ${PERIPH_ALL_SRCS}
)
target_include_directories(user_sim PRIVATE ${CMAKE_SOURCE_DIR}/user_config/template_step_by_step)

# B2 Example Controller Plugin DLL / Dylib
add_library(sample_vmc_plugin SHARED examples/sil_plugin/sample_vmc_plugin.c)
target_include_directories(sample_vmc_plugin PRIVATE ${CMAKE_SOURCE_DIR}/include)
if(NOT MSVC)
    target_compile_options(sample_vmc_plugin PRIVATE -O3 -fvisibility=hidden -Wall -Wextra -Werror)
endif()
