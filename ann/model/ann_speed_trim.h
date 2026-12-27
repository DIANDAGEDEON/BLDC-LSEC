#ifndef ANN_SPEED_TRIM_H
#define ANN_SPEED_TRIM_H

#include <stdint.h>
#include "ann_model_data.h"

#define ANN_MAX_TRIM_RPM 8
/* Activations are Q8, weights are Q10, and dot-product accumulators are Q18. */
#define ANN_ACTIVATION_CAP_Q8 8192L
#define ANN_Q10 1024L
#define ANN_OUTPUT_DIVISOR 262144L

static inline int32_t AnnClamp(int32_t value, int32_t low, int32_t high)
{
    if (value < low)
    {
        return low;
    }
    if (value > high)
    {
        return high;
    }
    return value;
}

static inline int32_t AnnRoundDivide(int32_t value, int32_t divisor)
{
    return value >= 0 ? (value + divisor/2L) / divisor :
                       -((-value + divisor/2L) / divisor);
}

static inline void AnnHidden(const int16_t *input, uint16_t inputs,
                             const int16_t *weight, const int32_t *bias,
                             int16_t *output, uint16_t outputs)
{
    uint16_t i, j;
    for (i = 0U; i < outputs; ++i)
    {
        int32_t sum = bias[i];
        for (j = 0U; j < inputs; ++j)
        {
            sum += (int32_t)input[j] * weight[i*inputs+j];
        }
        output[i] = (int16_t)AnnClamp(AnnRoundDivide(sum,ANN_Q10),0L,ANN_ACTIVATION_CAP_Q8);
    }
}

static inline int16_t AnnSpeedTrimRpm(const int32_t feature[8])
{
    int16_t x[8], h1[8], h2[4];
    int32_t sum = ann_b3[0];
    uint16_t i;

    for (i = 0U; i < 8U; ++i)
    {
        const int32_t delta = AnnClamp(feature[i] - ann_center[i], -ann_bound[i], ann_bound[i]);
        x[i] = (int16_t)AnnClamp(AnnRoundDivide(delta * ann_gain[i],256L),-1024L,1024L);
    }
    AnnHidden(x,8U,ann_w1,ann_b1,h1,8U);
    AnnHidden(h1,8U,ann_w2,ann_b2,h2,4U);
    for (i = 0U; i < 4U; ++i)
    {
        sum += (int32_t)h2[i] * ann_w3[i];
    }
    return (int16_t)AnnClamp(AnnRoundDivide(sum,ANN_OUTPUT_DIVISOR),-ANN_MAX_TRIM_RPM,ANN_MAX_TRIM_RPM);
}

#endif
