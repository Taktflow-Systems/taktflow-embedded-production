/**
 * @file    Swc_DriverInput.h
 * @brief   Steering wheel and service brake of the driver: plausibility and steering limits
 *
 * @safety_req SWR-CVC-036 to SWR-CVC-038
 * @traces_to  SSR-CVC-036 to SSR-CVC-038, TSR-053 to TSR-057
 *
 * @details  Two sensors for each input. The steering request is limited in angle and rate and handed to
 *           Swc_CvcCom; the brake request goes there as it is. Swc_VehicleState reacts to the status values.
 *
 * @copyright Taktflow Systems 2026
 */
#ifndef SWC_DRIVERINPUT_H
#define SWC_DRIVERINPUT_H

#include "Std_Types.h"

/* Status of an input, Driver_Input_SteerInputStatus and Driver_Input_BrakeInputStatus of 0x104 */
#define DRIVERINPUT_OK            0u
#define DRIVERINPUT_UNCONFIRMED   1u   /**< a faulty sample, the last good value holds  */
#define DRIVERINPUT_ONE_CHANNEL   2u   /**< brake only: one sensor lost, DEGRADED       */
#define DRIVERINPUT_FAULT         3u   /**< no usable value, SAFE_STOP                  */

typedef struct {
    uint8 fitted;   /**< FALSE on hardware without the four sensors: wheel centred, brake released */
} Swc_DriverInput_ConfigType;

/** @brief  Must run once before Swc_DriverInput_MainFunction. NULL leaves both inputs faulty. */
void Swc_DriverInput_Init(const Swc_DriverInput_ConfigType* ConfigPtr);

/** @brief  Every 10 ms, before Swc_Pedal: a driver who brakes takes the torque away in the same cycle */
void Swc_DriverInput_MainFunction(void);

#endif /* SWC_DRIVERINPUT_H */
