cmake_minimum_required(VERSION 3.16)
project(contact_sheet LANGUAGES C CXX)
find_package(ffir_video CONFIG REQUIRED)

add_executable(frame ../extract_frame.c)
target_compile_features(frame PRIVATE c_std_11)
target_link_libraries(frame PRIVATE ffir::video)

add_executable(strip strip.cpp)
target_compile_features(strip PRIVATE cxx_std_14)
target_link_libraries(strip PRIVATE ffir::video)
