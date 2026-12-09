cmake_minimum_required(VERSION 3.18)
project(ti_battery_formation_model C)
set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
set(SIM_YS_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../..")
add_subdirectory("${SIM_YS_ROOT}" sim_ys EXCLUDE_FROM_ALL)
file(GLOB PERIPHERAL_SOURCES CONFIGURE_DEPENDS "${SIM_YS_ROOT}/peripherals/*.c")
add_executable(battery_formation_model model.c ${PERIPHERAL_SOURCES}
    "${SIM_YS_ROOT}/core/config/sim_json.c"
    "${SIM_YS_ROOT}/control/compensators/pi_pif_pid.c")
set_target_properties(battery_formation_model PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin/$<0:>")
target_compile_definitions(battery_formation_model PRIVATE SIM_YS_SHARED=1)
target_include_directories(battery_formation_model PRIVATE
    "${SIM_YS_ROOT}/peripherals" "${SIM_YS_ROOT}/core/config"
    "${SIM_YS_ROOT}/control/compensators")
target_link_libraries(battery_formation_model PRIVATE sim_ys_core)
if(NOT MSVC)
    target_compile_options(battery_formation_model PRIVATE -Wall -Wextra -Werror -Wvla)
endif()
if(NOT WIN32)
    target_link_libraries(battery_formation_model PRIVATE m)
endif()
