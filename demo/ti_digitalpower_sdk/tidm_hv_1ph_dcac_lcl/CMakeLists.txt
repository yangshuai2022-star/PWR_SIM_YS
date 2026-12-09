cmake_minimum_required(VERSION 3.18)
project(ti_lcl_inverter_model C)
set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
set(SIM_YS_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../..")
add_subdirectory("${SIM_YS_ROOT}" sim_ys EXCLUDE_FROM_ALL)
file(GLOB PERIPHERAL_SOURCES CONFIGURE_DEPENDS "${SIM_YS_ROOT}/peripherals/*.c")
add_executable(lcl_inverter_model model.c ${PERIPHERAL_SOURCES}
    "${SIM_YS_ROOT}/core/config/sim_json.c"
    "${SIM_YS_ROOT}/control/compensators/pi_pif_pid.c"
    "${SIM_YS_ROOT}/control/compensators/pr_controller.c"
    "${SIM_YS_ROOT}/control/filters/iir_biquad.c"
    "${SIM_YS_ROOT}/control/threephase/pll_sogi.c"
    "${SIM_YS_ROOT}/control/threephase/transforms.c")
set_target_properties(lcl_inverter_model PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin/$<0:>")
target_compile_definitions(lcl_inverter_model PRIVATE SIM_YS_SHARED=1)
target_include_directories(lcl_inverter_model PRIVATE
    "${SIM_YS_ROOT}/peripherals" "${SIM_YS_ROOT}/core/config"
    "${SIM_YS_ROOT}/control/compensators" "${SIM_YS_ROOT}/control/filters"
    "${SIM_YS_ROOT}/control/threephase")
target_link_libraries(lcl_inverter_model PRIVATE sim_ys_core)
if(NOT MSVC)
    target_compile_options(lcl_inverter_model PRIVATE -Wall -Wextra -Werror -Wvla)
endif()
if(NOT WIN32)
    target_link_libraries(lcl_inverter_model PRIVATE m)
endif()
