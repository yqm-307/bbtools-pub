include_guard(GLOBAL)

option(BBT_STACK_USAGE_AUDIT "Collect GCC .su files and warn about large stack frames" OFF)

function(bbt_stack_usage_enable target)
    if(NOT BBT_STACK_USAGE_AUDIT)
        return()
    endif()
    set(gnu "$<OR:$<COMPILE_LANG_AND_ID:C,GNU>,$<COMPILE_LANG_AND_ID:CXX,GNU>>")
    target_compile_options(${target} PRIVATE
        "$<${gnu}:-Wframe-larger-than=1024;-Wstack-usage=1024;-fstack-usage>")
endfunction()
