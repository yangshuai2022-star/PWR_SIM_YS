#ifndef SIM_YS_PUBLIC_EXPORT_H
#define SIM_YS_PUBLIC_EXPORT_H

#include <stdint.h>

#define SIM_YS_ABI_VERSION 1U
#define SIM_YS_VERSION_STR "0.1.0"

#if defined(_WIN32) || defined(__CYGWIN__)
#  if defined(SIM_YS_STATIC)
#    define SIM_YS_API
#  elif defined(SIM_YS_BUILD_CORE)
#    define SIM_YS_API __declspec(dllexport)
#  else
#    define SIM_YS_API __declspec(dllimport)
#  endif
#  define SIM_YS_CALL __cdecl
#else
#  if defined(SIM_YS_BUILD_CORE) && (defined(__GNUC__) || defined(__clang__))
#    define SIM_YS_API __attribute__((visibility("default")))
#  else
#    define SIM_YS_API
#  endif
#  define SIM_YS_CALL
#endif

#ifdef __cplusplus
extern "C" {
#endif

SIM_YS_API uint32_t SIM_YS_CALL sim_ys_abi_version(void);
SIM_YS_API const char * SIM_YS_CALL sim_ys_version_string(void);

#ifdef __cplusplus
}
#endif

#endif
