set(CAN_APP_MAIN_SOURCE "main.c" CACHE STRING
    "Application entry point (main.c or main_tucson.c)")

set(CAN_APP_SOURCES "${CAN_APP_MAIN_SOURCE}")
if(NOT CAN_APP_MAIN_SOURCE STREQUAL "main_tucson.c")
    list(APPEND CAN_APP_SOURCES "main_tucson.c")
endif()

idf_component_register(SRCS ${CAN_APP_SOURCES}
                    INCLUDE_DIRS "."
                    REQUIRES app_setup can_services c_oled nvs_flash)

if(CAN_APP_MAIN_SOURCE STREQUAL "main_tucson.c")
    target_compile_definitions(${COMPONENT_LIB} PRIVATE TUCSON_SIMULATOR_MAIN)
endif()
