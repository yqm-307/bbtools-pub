/**
 * @file ClassLayout.cc
 * @brief 类布局示例的非平凡实现；空函数和单语句访问器保留在主头。
 */
#include "ClassLayout.hpp"

void Reader::Advance(std::size_t n)
{
    AdvanceProgress(n);
    HookOnData();
}

void Reader::AdvanceProgress(std::size_t n)
{
    m_progress += n;
    if (m_notify && m_on_progress)
        m_on_progress(m_progress);
}
